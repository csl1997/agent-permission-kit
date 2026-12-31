#!/usr/bin/env python3
"""Explain local permission friction. Never approve an operation or apply a change."""

import sys

sys.dont_write_bytecode = True

import argparse
from datetime import datetime, timedelta, timezone
import json
from math import sqrt
import os
from pathlib import Path
import stat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as common
import apk_observe as obs
import permission_report as report
from permission_presets import PRESETS, validate_presets

PRESET_FOR = {"routine_git_read": "readonly_git", "routine_build_test": "common_build"}
STAGE = ("git", "add")
MESSAGES = {
    "review": ("Read only. Hard rule 1 requires the owner's direct approval after reviewing the full diff.",
               "仅供分析。按硬约束 1，采纳前须由本人审阅完整差异并直接批准。"),
    "refused": ("Denied or blocked. Do not relax this rule.", "存在拒绝或拦截，暂不建议放行。"),
    "insufficient": ("Too few votes or low confidence. No conclusion.", "样本或置信不足，不下结论。"),
    "excluded": ("Excluded from suggestions by policy or danger defaults.", "策略排除或危险类别默认排除。"),
    "risk": ("HIGH RISK opt-in. Review each effect manually.", "高风险类别已显式纳入，请逐项人工复核。"),
    "unknown": ("No majority origin. Check missing or conflicting evidence.", "来源不明或无过半来源，请检查观测缺口。"),
    "sandbox": ("Sandbox boundary. Check workspaces, tools/codex_temp_gate.py (POSIX), tools/doctor.py or tools/inspect_local.py.",
                "沙箱边界打断。检查 workspaces、tools/codex_temp_gate.py（POSIX），或运行 tools/doctor.py、tools/inspect_local.py。"),
    "escalation": ("Explicit escalation. Verify the task needs wider scope or keep manual review.",
                   "显式提权请求。核实任务是否需要扩大范围，或保留人工把关。"),
    "friction": ("Frequent friction. A category cannot identify a safe subcommand. Review individual commands, "
                 "especially interpreters, shell wrappers and writes.",
                 "高频摩擦。类别无法确定安全的子命令，请人工核查具体操作，尤其是解释器、脚本包装和未细分写入。"),
    "conflict": ("Candidate overlaps a deny or dangerous prefix. Check the policy with tools/doctor.py.",
                 "候选与拒绝或危险前缀重叠，请运行 tools/doctor.py 核查策略。"),
    "drift": ("Already configured. Run tools/doctor.py to check drift and broader conflicting rules.",
              "策略已有此项仍频繁打断，请运行 tools/doctor.py 排查漂移或更宽的冲突规则。"),
    "preset": ("Review the entire preset before merging it into the root presets list.",
               "请核查预设的全部命令，再决定是否合并到顶层 presets。"),
    "build": ("Builds and tests can execute project code.", "构建和测试可能执行项目代码。"),
    "stage": ("Review this prefix in the existing allow table. Check all staging targets.",
              "请在已有允许表中复核此前缀，检查全部暂存目标。"),
    "wait": ("Waiting or cancellation. Investigate delays, never grant access on that basis.",
             "存在等待或取消，请排查阻塞，不能据此放行。"),
    "gap": ("Unlinked requests. Check callback correlation before interpreting counts.",
            "存在未关联请求，请核查回调关联，避免误读次数。"),
}


def wilson_lower(approved, votes):
    if not approved:
        return 0.0 if votes else None
    p, z = approved / votes, 1.96
    correction = z**2 / votes
    margin = z * sqrt((p * (1 - p) + correction / 4) / votes)
    return (p + correction / 2 - margin) / (1 + correction)


def settings(path, now):
    data = common.read_config(path) if path else {"mode": "normal", "workspaces": ["."]}
    cfg = common.parse(data, os.path.dirname(path) if path else ".")
    cfg.presets = validate_presets(data.get("presets"))
    learning = data.get("learning", {})
    if not isinstance(learning, dict) or learning.keys() - {
        "enabled", "categories_opt_in", "categories_excluded", "suggestion_ttl_days"
    }:
        raise ValueError
    cfg.enabled = learning.get("enabled", False) if path else None
    ttl = learning.get("suggestion_ttl_days", 7)
    if (path and type(cfg.enabled) is not bool) or type(ttl) is not int or ttl < 1:
        raise ValueError
    cfg.ttl = ttl
    cfg.expires = (now + timedelta(days=ttl)).isoformat(timespec="seconds").replace("+00:00", "Z")

    def ids(key):
        names = learning.get(key, [])
        if not isinstance(names, list) or any(not isinstance(n, str) or not common.CATEGORY_ID.fullmatch(n)
                                              for n in names):
            raise ValueError
        return set(names)

    cfg.opted = {obs.category_id(name) for name in ids("categories_opt_in")}
    excluded = ids("categories_excluded")
    cfg.excluded = excluded | {obs.category_id(name) for name in excluded}
    if not isinstance(cfg.learned, list):
        raise ValueError
    cfg.invalid_rules = sum(common.learned_status(r, now) == "invalid" for r in cfg.learned)
    cfg.staging = common.covering(STAGE, cfg.allow["command_prefixes"]) is not None or any(
        common.learned_status(r, now) == "active" and r.get("match") == "prefix"
        and common.covering(STAGE, [r["argv"]]) is not None
        for r in cfg.learned)
    return cfg


def conflicts(prefixes, cfg):
    protected = list(cfg.deny["command_prefixes"])
    for rules in cfg.cats.values():
        protected.extend(rules["command_prefixes"])
    return any(p[:len(q)] == q or q[:len(p)] == p for p in prefixes for q in protected)


def recommendation(group, cat, cfg, args):
    if group["denied"] or group["blocked"]:
        return "refused"
    if group["human_votes"] < args.min_samples or group["wilson_lower"] < args.min_confidence:
        return "insufficient"
    if group["excluded"]:
        return "excluded"
    if group["origin"] != "rule":
        return group["origin"]
    # A burst of unanswered requests must never manufacture rule support.
    if group["vote_origin_rule"] * 2 <= group["human_votes"]:
        return "unknown"
    preset = PRESET_FOR.get(cat)
    if not preset and cat != "git_stage":
        return "friction"
    group["target"] = preset or "git add"
    already_configured = preset in cfg.presets if preset else cfg.staging
    if already_configured:
        return "drift"
    if cat in cfg.deny["categories"] or conflicts(PRESETS[preset] if preset else [STAGE], cfg):
        return "conflict"
    group["suggestion_expires"] = cfg.expires
    if preset:
        group["toml"] = "presets = " + json.dumps([*cfg.presets, preset])
        return "preset"
    group["toml"] = "[always_allow]\ncommand_prefixes = " + json.dumps([STAGE])
    return "stage"


def analyze(args, now):
    def msg(key):
        return MESSAGES[key][args.lang == "zh"]

    cfg = settings(args.policy, now)
    projects, categories = report.display_labels(args.project, obs.policy_categories(args.policy, parsed=cfg))
    end = now
    if args.end is not None:
        end = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if end.date().isoformat() != args.end:
            raise ValueError
    path = Path(args.directory).absolute() / obs.FILE
    obs.check_directory(path.parent)
    info = path.lstat()
    if common.is_link(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError
    totals, groups = report.summarize(report.read(path), int(end.timestamp()*1000), days=args.days, vote_origins=True)
    notice = ("learning.enabled = false · " if cfg.enabled is False else "") + msg("review")
    result = dict(notice=notice, learning_enabled=cfg.enabled, suggestion_ttl_days=cfg.ttl,
                  days=args.days, end=end.isoformat(), min_samples=args.min_samples,
                  min_confidence=args.min_confidence, invalid_lines=totals["invalid"],
                  invalid_learned_rules=cfg.invalid_rules, groups=[], diagnostics=[])
    for (platform, project, cat), counts in sorted(groups.items()):
        key = dict(platform=platform, project=projects.get(project, project[:8]), category=categories.get(cat, cat))
        votes = counts["approved"] + counts["denied"]
        origins = {"origin_" + name: counts["origin_" + name] for name in obs.ORIGINS}
        total = sum(origins.values())
        majority = next((name for name in obs.ORIGINS if origins["origin_" + name] * 2 > total), "unknown")
        dangerous = cat in common.BUILTIN or cat.startswith("custom-")
        excluded = cat in cfg.excluded or (dangerous and cat not in cfg.opted)
        group = dict(key, **{k: counts[k] for k in (*obs.DECISIONS, "request_gaps")}, **origins,
                     origin=majority, vote_origin_rule=counts["vote_origin_rule"],
                     human_votes=votes, approval_rate=counts["approved"] / votes if votes else None,
                     wilson_lower=wilson_lower(counts["approved"], votes), dangerous=dangerous, excluded=excluded)
        kind = recommendation(group, cat, cfg, args)
        group.update(kind=kind, message=msg(kind))
        if dangerous and not excluded:
            group["message"] = msg("risk") + " " + group["message"]
        if kind == "preset" and cat == "routine_build_test":
            group["message"] += " " + msg("build")
        result["groups"].append(group)
        if counts["timeout"] or counts["cancelled"]:
            result["diagnostics"].append(dict(key, kind="wait", message=msg("wait"),
                                              timeout=counts["timeout"], cancelled=counts["cancelled"]))
        if counts["request_gaps"]:
            result["diagnostics"].append(dict(key, kind="gap", message=msg("gap"), request_gaps=counts["request_gaps"]))
    return result


def render(result, lang):
    zh = lang == "zh"
    lines = [result["notice"], ("统计窗口" if zh else "Window") + f" {result['days']}d < {result['end']}",
             f"Wilson 95% (z=1.96)  min_samples={result['min_samples']}  min_confidence={result['min_confidence']}",
             f"invalid_lines={result['invalid_lines']}  invalid_learned_rules={result['invalid_learned_rules']}"]
    if not result["groups"]:
        lines.append("窗口内没有操作记录。" if zh else "No operations in this window.")
    for g in result["groups"]:
        rates = (f"approval_rate={g['approval_rate']:.1%}  wilson_lower={g['wilson_lower']:.1%}"
                 if g["human_votes"] else ("没有人工投票" if zh else "No human votes"))
        lines += ["", f"{g['platform']}/{g['project']}/{g['category']}",
                  f"  human_votes={g['human_votes']}  {rates}",
                  "  " + "  ".join(f"{k}={g[k]}" for k in (*obs.DECISIONS, "request_gaps")
                                    if g[k] or k in ("approved", "denied", "blocked")),
                  "  " + "  ".join(f"{k}={g['origin_'+k]}" for k in obs.ORIGINS) + f"  vote_origin_rule={g['vote_origin_rule']}",
                  "  " + (g["target"] + " · " if "target" in g else "") + g["message"]]
        if "toml" in g:
            lines += [("  建议失效时间 " if zh else "  Suggestion expires ") + g["suggestion_expires"], g["toml"]]
    if result["diagnostics"]:
        lines += ["", "等待与观测缺口" if zh else "Delays and observation gaps"]
        for d in result["diagnostics"]:
            lines.append(f"{d['platform']}/{d['project']}/{d['category']} · {d['message']}")
    return "\n".join(lines)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See --help.\n")


def main(argv=None):
    common.cli_output()
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--directory", default=os.getenv("APK_LOG_DIR"), help="journal directory (APK_LOG_DIR)")
    parser.add_argument("--project", default=os.getenv("APK_PROJECT"), help="display a matching alias (APK_PROJECT)")
    parser.add_argument("--policy", default=os.getenv("APK_POLICY"), help="check an existing policy (APK_POLICY)")
    parser.add_argument("--days", type=int, choices=range(1, report.MAX_DAYS+1), default=report.MAX_DAYS)
    parser.add_argument("--end", help="exclusive UTC midnight (YYYY-MM-DD), default now")
    parser.add_argument("--min-samples", type=int, default=5)
    parser.add_argument("--min-confidence", type=float, default=0.55)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    args = parser.parse_args(argv)
    if not args.directory or args.policy == "" or args.min_samples < 1 or not 0 < args.min_confidence < 1:
        parser.error(None)
    try:
        result = analyze(args, datetime.now(timezone.utc))
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.format == "json" else render(result, args.lang))
    except (common.Failure, ValueError, OSError, OverflowError, RecursionError):
        print("请检查日志、策略、学习设置和结束日期。" if args.lang == "zh" else
              "Check journal, policy, learning settings and end date.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
