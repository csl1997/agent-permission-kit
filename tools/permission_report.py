"""Local permission report, defaulting to seven days."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

import _common as common
from apk_observe import (CATEGORIES, DECISIONS, DESKTOP, FILE, ORIGINS, RESULTS, TASKS,
                         category_id, digest, policy_categories, unique_origin, valid)

DAY = 86400 * 1000
WEEK = 7 * DAY
MAX_DAYS = 14


def read(path):
    with path.open("rb") as stream:
        for line in stream:
            try:
                yield json.loads(line)
            except (ValueError, RecursionError):
                yield None


def _desktop_evidence(counts, events, decision, key, executions):
    # An observed tool interval can include execution and scheduling. Never count it as approval wait.
    starts = [e["at"] for e in events if e["event"] == "start"]
    finishes = [e["at"] for e in events if e["event"] == "finish"]
    if len(starts) == len(finishes) == 1 and starts[0] <= finishes[0]:
        duration = finishes[0] - starts[0]
        counts["spans"] += 1
        counts["max_span_ms"] = max(counts["max_span_ms"], duration)
        if duration >= 5 * 60 * 1000:
            counts["spans_ge_5m"] += 1
    if executions is not None and (starts or finishes):
        counts[executions.get(key, "exit_missing")] += 1
    if any(e["event"] == "request" for e in events):
        if decision in ("approved", "denied"):
            counts["request_user"] += 1
        elif decision in ("auto", "blocked"):
            counts["request_automatic"] += 1
        else:
            counts["request_unresolved"] += 1


def summarize(rows, end, *, days=7, executions=None, vote_origins=False):
    """One observation per operation, attributed to its first event, as of end (exclusive)."""
    if type(days) is not int or not 1 <= days <= MAX_DAYS:
        raise ValueError("invalid report window")
    start = end - days * DAY
    calls = defaultdict(list)
    groups = defaultdict(Counter)
    totals = Counter()
    for row in rows:
        if not valid(row):
            totals["invalid"] += 1
        elif row["at"] < end:
            if row["event"] in ("gap", "request_gap"):
                if row["at"] >= start:
                    totals["unlinked"] += 1
                    if row["event"] == "request_gap":
                        totals["unlinked_requests"] += 1
                        groups[row["platform"], row["project"], row["category"]]["request_gaps"] += 1
            else:
                calls[row["platform"], row["project"], row["op"]].append(row)

    for key, events in calls.items():
        platform, project, _ = key
        events.sort(key=lambda e: e["at"])
        if events[0]["at"] < start:
            continue
        kinds = {e["event"] for e in events}
        outcomes = kinds.intersection(TASKS)
        if outcomes:
            totals[next(e["event"] for e in reversed(events) if e["event"] in TASKS)] += 1
            continue
        cats = {e["category"] for e in events} - {"unclassified", "other"}
        category = next(iter(cats)) if len(cats) == 1 else "unclassified"
        if not cats and any(e["category"] == "other" for e in events):
            category = "other"
        decisions = {e["event"] for e in events if e["event"] in DECISIONS
                     and e["event"] != "unknown" and e["source"] != "tool"}
        # Hermes may send a smart denial to the owner for a one-shot override.
        if platform == "hermes" and any(e["source"] == "smart" and e["event"] == "blocked" for e in events):
            if any(e["source"] in ("cli", "gateway") and e["event"] in ("request", "approved", "denied",
                                                                      "cancelled", "timeout") for e in events):
                decisions.discard("blocked")
        if "shared" in decisions:
            decision = "shared"
        elif len(decisions) == 1:
            decision = next(iter(decisions))
        elif not decisions and any(e["source"] == "tool" and e["event"] == "blocked" for e in events):
            decision = "blocked"
        else:
            decision = "unknown"
        counts = groups[platform, project, category]
        counts["operations"] += 1
        counts[decision] += 1
        if platform == DESKTOP:
            _desktop_evidence(counts, events, decision, key, executions)
            hooked = any(e["source"] == "hook" for e in events)
            telemetry = any(e["source"] != "hook" for e in events)
            counts["joined" if hooked and telemetry else "hook_only" if hooked else "telemetry_only"] += 1
        if decision in ("auto", "blocked"):
            sources = {e["source"] for e in events if e["event"] == decision}
            if sources == {"config"}:
                counts["config_decisions"] += 1
            elif sources == {"reviewer"}:
                counts["reviewer_decisions"] += 1
        if decision == "auto" and (category in common.BUILTIN or category.startswith("custom-")):
            counts["danger_auto"] += 1
        results = kinds.intersection(RESULTS)
        if len(results) == 1:
            counts[next(iter(results))] += 1
        elif len(results) > 1:
            counts["result_conflict"] += 1
        elif decision in ("approved", "auto") or "finish" in kinds or (decision == "unknown" and "start" in kinds):
            counts["missing_result"] += 1
        if decision == "shared":
            continue
        if kinds.intersection(("request", "approved", "denied", "blocked")):
            origin = unique_origin(e.get("origin", "unknown") for e in events)
            counts["origin_" + origin] += 1
            if vote_origins and decision in ("approved", "denied"):
                counts["vote_origin_" + origin] += 1
        requests = [e["at"] for e in events if e["event"] == "request"]
        if requests:
            counts["requests"] += 1
        # Demand for review, never a count of dialogs seen on screen.
        if (requests and decision not in ("auto", "blocked")) or decision in ("approved", "denied"):
            counts["prompts"] += 1
        if requests and decision in ("approved", "denied", "timeout", "cancelled"):
            answers = [e for e in events if e["event"] == decision]
            if platform == DESKTOP and (len(requests) != 1 or len(answers) != 1
                    or answers[0]["clock"] != "event" or answers[0]["source"] != "user"):
                continue
            answered = answers[0]["at"]
            if answered >= requests[0]:
                counts["wait_ms"] += answered - requests[0]
                counts["timed"] += 1

    for (_, _, cat), counts in groups.items():
        if cat not in ("other", "unclassified"):
            counts["repeat"] = max(0, counts["prompts"] - 1)
            counts["repeat_samples"] = counts["prompts"]
        for name, value in counts.items():
            if name == "max_span_ms":
                totals[name] = max(totals[name], value)
            else:
                totals[name] += value
    return totals, groups


def rate(a, b):
    return f"{a}/{b} ({a/b:.1%})" if b else "no sample"


def auto_rate(c):
    return rate(c["auto"], sum(c[k] for k in ("approved", "denied", "auto", "blocked")))


def wait_time(counts):
    return f"{counts['wait_ms']/1000:.1f}s" if counts["timed"] else "no sample"


def repeat_count(counts):
    return str(counts["repeat"]) if counts["repeat_samples"] else "no sample"


def origin_summary(counts):
    return " | ".join(f"{label} {counts['origin_' + label]}" for label in ORIGINS)


def display_labels(project, cats):
    # Match full stored identifiers only after grouping. Never print policy values or paths.
    projects = {}
    if project and project.strip() and project.isprintable() and not any(c in project for c in "|/\\"):
        projects[digest(project)] = project
    categories = {}
    for name in cats:
        if name not in common.BUILTIN:
            key = category_id(name)
            label = f"custom:{name}" if name in CATEGORIES else name
            categories[key] = key if key in categories else label
    return projects, categories


def render(rows, end, *, project=None, policy=None, days=7, executions=None):
    t, groups = summarize(rows, end, days=days, executions=executions)
    projects, categories = display_labels(project, policy_categories(policy) if policy else ())

    def stamp(ms):
        return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds")

    lines = [
        f"## Permission report · {stamp(end-days*DAY)} to {stamp(end)} (exclusive)",
        "",
        f"- Operations {t['operations']} | human approval {rate(t['approved'], t['approved']+t['denied'])}"
        f" | auto {auto_rate(t)} (dangerous {t['danger_auto']}) | policy blocked {t['blocked']}",
        f"- Interruption origins by operation · {origin_summary(t)} (missing or conflicting evidence = unknown)",
        f"- Linked requests {t['requests']} | unlinked request callbacks {t['unlinked_requests']}"
        f" | repeated review category {repeat_count(t)} | observed wait {wait_time(t)}"
        f" ({t['timed']} timed) | timeout {t['timeout']} | cancelled {t['cancelled']} | shared {t['shared']}",
        f"- Tool success {t['ok']} | tool failure {t['error']} | task completion (explicit) "
        + rate(t["completed"], sum(t[k] for k in TASKS)),
        f"- Gaps: unknown decision {t['unknown']} | missing result {t['missing_result']} | "
        f"conflicting results {t['result_conflict']} | unlinked events {t['unlinked']} | invalid lines (whole file) {t['invalid']}",
    ]
    if any(platform == DESKTOP for platform, _, _ in groups):
        lines.append(f"- Desktop requests with IDs · human vote {t['request_user']} | "
                     f"automatic decision {t['request_automatic']} | no clear vote or decision {t['request_unresolved']}")
        if t["spans"]:
            lines.append(f"- Desktop start to finish, including execution · longest {t['max_span_ms']/1000:.1f}s "
                         f"| at least 5 min {rate(t['spans_ge_5m'], t['spans'])}")
        if executions is not None:
            lines.append(f"- Desktop execution metadata · zero exit code {t['exit_zero']} | nonzero {t['exit_nonzero']} | "
                         f"failed without code {t['failed_no_exit']} | conflicting {t['exit_conflict']} | "
                         f"missing {t['exit_missing']} (separate from telemetry)")
    lines.extend([
        "",
        "| Platform / project / category | Ops | Requests | Unlinked requests | Human approval | Auto share | "
        f"Block | Timeout | Cancel | Unknown | Shared | Repeat | Wait | Origins ({'/'.join(ORIGINS)}) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for (platform, project_id, cat), c in sorted(groups.items(), key=lambda pair: (-pair[1]["request_gaps"],
                                                                                -pair[1]["prompts"])):
        label = projects.get(project_id, project_id[:8])
        distribution = "/".join(str(c["origin_" + name]) for name in ORIGINS)
        lines.append(f"| {platform}/{label}/{categories.get(cat, cat)} | {c['operations']} | "
                     f"{c['requests']} | {c['request_gaps']} | "
                     f"{rate(c['approved'], c['approved']+c['denied'])} | {auto_rate(c)} | {c['blocked']} | "
                     f"{c['timeout']} | {c['cancelled']} | {c['unknown']} | {c['shared']} | "
                     f"{repeat_count(c)} | {wait_time(c)} | {distribution} |")
    lines.extend(["", "Requests do not prove a visible prompt. Unlinked callbacks may overlap other rows.",
                  "Only observed decisions count. Auto and shared responses are not human votes."])
    return "\n".join(lines)


def main():
    common.cli_output()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", default=os.getenv("APK_LOG_DIR"), help="local journal directory")
    parser.add_argument("--project", default=os.getenv("APK_PROJECT"), help="display the matching local project alias")
    parser.add_argument("--policy", default=os.getenv("APK_POLICY"), help="use policy IDs to label matching categories")
    parser.add_argument("--end", help="exclusive end date at midnight UTC (YYYY-MM-DD), default now")
    parser.add_argument("--days", type=int, choices=range(1, MAX_DAYS+1), default=7)
    args = parser.parse_args()
    if not args.directory:
        parser.error("specify --directory or APK_LOG_DIR")
    try:
        end = (int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) * 1000
               if args.end else time.time_ns() // 1_000_000)
        print(render(read(Path(args.directory) / FILE), end, project=args.project, policy=args.policy, days=args.days))
    except common.Failure:
        sys.exit("Cannot read policy. Check --policy or APK_POLICY.")
    except (OSError, ValueError, OverflowError):
        sys.exit("Cannot read journal or date. Check the directory and --end.")


if __name__ == "__main__":
    main()
