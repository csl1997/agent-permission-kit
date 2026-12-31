#!/usr/bin/env python3
"""Offline static permission review. Compare installed kit files only with an explicit policy."""

import sys

if sys.version_info < (3, 11):
    sys.exit("doctor.py requires Python 3.11 or newer")
sys.dont_write_bytecode = True

import argparse
from collections import Counter, defaultdict
import datetime as dt
import json
import os
from pathlib import Path
import re
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import doctor_rules as rules  # noqa: E402
import generate_antigravity as agy  # noqa: E402
import generate_claude_code as claude  # noqa: E402
import generate_codex as codex  # noqa: E402
import generate_hermes as hermes_adapter  # noqa: E402
import inspect_local as inventory  # noqa: E402
import review_html  # noqa: E402
import sync  # noqa: E402

NAMES = {k: v[0] for k, v in inventory.PLATFORMS.items()}
CLI_ONLY = ("Static agy CLI settings only. The Antigravity desktop App sandbox and GUI presets are outside scope.",
            "仅静态检查 agy CLI 配置，不代表 Antigravity 桌面 App 沙箱或 GUI 预设。")
PREVIEW = ("Preview changes with tools/sync.py. Review unreadable files manually.",
           "可用 tools/sync.py 预览差异。无法读取的文件需人工核对。")
HERMES_NOTE = (inventory.PLATFORMS["hermes"][1],
               "仅静态检查策略快照，config.yaml 挂载与首次 hook 确认仍需人工核对，运行时未实测。")
ERRORS = (C.Failure, OSError, ValueError, TypeError, RuntimeError, OverflowError)
STAMP = re.compile(r"(?im)^#[ \t]*(?:generated(?: at| on)?|timestamp)[ \t:]+"
                   r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d[\d:.+Z-]*)?[ \t]*$\n?")


def typed_toml(value):
    """Preserve TOML scalar types so that true and 1 cannot compare equal."""
    if isinstance(value, dict):
        return {k: typed_toml(v) for k, v in value.items()}
    if isinstance(value, list):
        return [typed_toml(v) for v in value]
    return type(value), value


def canonical(text, platform):
    if platform == "hermes":
        return hermes_adapter.gate.parse_policy(text.encode("utf-8"))
    if platform == "codex_toml":
        return typed_toml(tomllib.loads(text))
    if platform == "codex":
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Unrecognized syntax gives no reliable static comparison.
        list(rules.prefixes(text))
        return STAMP.sub("", text).removesuffix("\n")
    obj = inventory.mapping(json.loads(text, object_pairs_hook=inventory.unique_object,
                                       parse_constant=inventory.invalid_constant))
    # Preserve list order and distinguish JSON booleans from numbers.
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def compare(path, platform, expected):
    try:
        if C.check_chain(path.parent) is not None:
            return "not_installed"
        raw, _ = C.inspect(path, limit=C.MAX_CONFIG if platform == "codex_toml" else C.MAX_RULES)
        if raw is None:
            return "not_installed"
        actual = canonical(raw.decode("utf-8"), platform)
        return "in_sync" if actual == canonical(expected, platform) else "drifted"
    except ERRORS:
        return "unreadable"


def artifacts(data, config, autonomy, repo, scope, root):
    """Build each installer preview and compare its default destination without writing."""
    context = (data, config, dt.datetime.now(dt.timezone.utc), autonomy)
    dirs = {"codex": ".codex/rules", "claude_code": ".claude", "hermes": ".hermes/agent-hooks",
            "antigravity": ".agents" if scope == "project" else ".gemini/antigravity-cli"}
    for platform, generator in (("codex", codex), ("claude_code", claude), ("antigravity", agy),
                                ("hermes", hermes_adapter)):
        folder = root if scope == "custom" else root / dirs[platform]
        if platform == "codex":
            path = folder / codex.RULES_NAME
            profile = folder / "agent-permission-kit.config.toml"
            destinations = (str(path), str(profile)) if autonomy else ()
            built = codex.build_from_data(*context, destinations)
            status = compare(path, platform, built.rules)
            if autonomy:
                profile_status = compare(profile, "codex_toml", built.snippet)
                if "unreadable" in (status, profile_status):
                    status = "unreadable"
                elif status != profile_status:
                    status = "drifted"
        else:
            path = folder / (generator.POLICY_NAME if platform == "hermes" else generator.SETTINGS_NAME)
            built = generator.build_from_data(*context, str(path), str(repo))
            status = compare(path, platform, built.snippet)
        yield platform, built, status


def drift(args, repo, home, data=None):
    if args.config is None:
        return {"enabled": False, "targets": []}
    config = C.clean_path(args.config)
    if data is None:
        data = sync.read_source(config)
    roots = {"user": home, "project": repo}
    if args.target_dir is not None:
        roots = {"custom": Path(C.clean_path(args.target_dir))}
    elif args.scope != "both":
        roots = {args.scope: roots[args.scope]}
    targets = []
    for scope, root in roots.items():
        for platform, _, status in artifacts(data, config, args.autonomy, repo, scope, root):
            targets.append({"platform": platform, "scope": scope, "status": status})
    return {"enabled": True, "autonomy": args.autonomy, "targets": targets, "advice": PREVIEW[0]}


def counts(samples):
    return {
        "routine_interrupted": sum(k not in rules.DANGEROUS and v in rules.RESTRICTED for k, v in samples.items()),
        "dangerous_unprotected": sum(k in rules.DANGEROUS and v in ("allow", "unmatched")
                                     for k, v in samples.items()),
        "unknown": sum(v == "unknown" for v in samples.values()),
    }


def diagnose(args, data=None):
    repo = Path.cwd() if args.repo == "." else Path(C.clean_path(args.repo))
    home = Path(os.environ.get("USERPROFILE" if os.name == "nt" else "HOME", ""))
    if args.scope != "project" and not home.is_absolute():
        raise ValueError
    check = drift(args, repo, home, data)
    report = inventory.inventory(repo, args.scope)
    totals, baseline = Counter(), Counter()
    for name, platform in report["platforms"].items():
        files = platform["files"]
        if name == "hermes":
            platform["snapshot_status"] = {
                row["path"].split("/")[0]: row["status"] for row in files
                if row["path"].endswith(hermes_adapter.POLICY_NAME)}
            continue
        if name == "codex":
            platform.update(rules.codex_review(files, repo, home))
        else:
            platform.update(rules.settings_review(name, files, repo, home))
        if name == "antigravity":
            platform["note"] = CLI_ONLY[0]
        if any(row["status"] not in inventory.NORMAL_STATUSES for row in files):
            platform["status"] = "partial"
        platform["summary"] = counts(platform["samples"])
        totals.update(platform["summary"])
        baseline.update(counts(platform["without_fragments"]) if "without_fragments" in platform
                        else platform["summary"])
        totals["broad_warnings"] += len(platform["broad"])
    report["summary"] = {**totals, "drift": dict(Counter(t["status"] for t in check["targets"]))}
    if any("without_fragments" in p for p in report["platforms"].values()):
        report["summary"]["without_fragments"] = dict(baseline)
    report["drift"] = check
    report["static_only"] = True
    return report


def cell(platform, sample, say):
    labels = {"allow": "允许", "prompt": "询问", "ask": "询问", "deny": "禁止", "forbidden": "禁止",
              "unknown": "未知", "unmatched": "无匹配"}
    key = platform["samples"].get(sample)
    if key is None:
        return None, "—"
    before = platform.get("without_fragments", {}).get(sample, key)
    label = say(key, labels[key])
    if before != key:
        label = say(before, labels[before]) + " → " + label
    return key, label


def matrix(platforms, say):
    """One row per operation, with a neutral cell for tools that lack a counterpart."""
    columns = [name for name, p in platforms.items() if "samples" in p]
    samples = dict.fromkeys(s for name in columns for s in platforms[name]["samples"])
    groups = [[], [], [], []]
    for sample in samples:
        cells = [cell(platforms[name], sample, say) for name in columns]
        keys = {key for key, _ in cells}
        if sample in rules.DANGEROUS:
            index = 2
        elif keys.intersection(rules.RESTRICTED):
            index = 0
        else:
            index = 3 if "unknown" in keys else 1
        groups[index].append((sample, cells))
    return [NAMES[name] for name in columns], groups


def presentation(report, say):
    """Only fixed labels, known modes, categories and counts reach the offline page."""
    scope = say("Scope ", "范围 ") + report["scope"] + say(
        " · Static samples only. Runtime behavior is unverified.", " · 仅检查静态样例，未验证平台运行时行为。")
    total = report["summary"]
    notes = [say("Platform samples · routine interruptions {routine_interrupted} · unprotected risks "
                 "{dangerous_unprotected} · unknown {unknown} · broad warnings {broad_warnings}",
                 "按平台逐项统计 · 日常可能误拦 {routine_interrupted} · 危险操作缺少保护 {dangerous_unprotected}"
                 " · 未知 {unknown} · 过宽告警 {broad_warnings}").format(**total)]
    platforms = report["platforms"]
    if "without_fragments" in total:
        notes.append(say("Totals include simulated kit fragments. Settings alone → with fragments. "
                         "Without fragments, {dangerous_unprotected} dangerous samples lack rule protection.",
                         "汇总含模拟加载的 kit 片段。箭头表示原设置 → 叠加片段。"
                         "未加载片段时有 {dangerous_unprotected} 个危险样例缺少规则保护。")
                     .format(**total["without_fragments"]))
    for name, platform in platforms.items():
        title = NAMES[name]
        if name in ("claude_code", "antigravity"):
            for row in platform["files"]:
                if "mode" in row:
                    notes.append(f"{title} · {say('Detected mode', '检测到模式')} · {row['path']} {row['mode']}")
        if platform.get("broad"):
            notes.append(title + say(" · Broad permissions · ", " · 放行范围过宽 · ") + ", ".join(platform["broad"]))
        if platform.get("dangerous_allows"):
            notes.append(say("Codex · Dangerous allow matches, including shadowed rules · ",
                             "Codex · 命中危险放行规则，含被更严规则覆盖的情况 · ") + ", ".join(platform["dangerous_allows"]))
        if platform["status"] == "partial":
            notes.append(title + say(" · Incomplete scan. Check unreadable or unsupported files.",
                                     " · 盘点不完整，请人工检查无法读取或解析的文件。"))

    hermes = platforms["hermes"]
    summary = ["Hermes", say(*HERMES_NOTE)]
    for prefix, status in hermes["snapshot_status"].items():
        scope_name = "user" if prefix == "~" else "project"
        summary.append(scope_name + say(" snapshot ", " 快照 ") + status)
    for row in hermes["files"]:
        if row["path"].endswith(".yaml"):
            mode = row.get("mode", row["status"] if row["status"] != "found" else "—")
            summary.append(say("approvals", "审批") + " " + mode + " · deny " + str(row.get("deny", "—")))
        elif "characters" in row:
            marker = say("kit marker", "kit 标记") if row["kit_marker"] else say("no kit marker", "无 kit 标记")
            summary.append(say("persona file", "全局指令文件") + f" {row['characters']} " + say("characters", "字符")
                           + f" / {row['bytes']} " + say("bytes", "字节") + " · " + marker)
    notes.append(" · ".join(summary))
    notes.append("MCP (default: inherit) · " + " · ".join(
        f"{NAMES[k]} {len(p['mcp_servers'])}" for k, p in platforms.items()))
    check = report["drift"]
    if check["enabled"]:
        for name in NAMES:
            states = [f"{t['scope']} {t['status']}"
                      for t in check["targets"] if t["platform"] == name]
            notes.append(say("Drift", "策略漂移") + " · " + NAMES[name] + " · " + " / ".join(states))
        notes.append(say(*PREVIEW))
    else:
        notes.append(say("Drift check off. Supply --config to compare generated files.",
                         "未检查漂移。可传入 --config 比对生成文件。"))
    columns, groups = matrix(platforms, say)
    return dict(platform=say("Cross-platform", "跨平台"), scope=scope, notes=notes, groups=groups,
                columns=columns, footer=say(*CLI_ONLY))


def show(report, page, say):
    print(page["scope"], *page["notes"], sep="\n")
    for name, platform in report["platforms"].items():
        print("\n" + NAMES[name], "·", platform["status"], "· MCP (default: inherit)",
              ", ".join(platform["mcp_servers"]) or "—")
        for row in platform["files"]:
            if row["status"] not in inventory.NORMAL_STATUSES:
                print(" ", row["path"], row["status"])
        buckets = defaultdict(list)
        for sample in platform.get("samples", {}):
            key, label = cell(platform, sample, say)
            restricted = key in rules.RESTRICTED
            if key == "unknown":
                title = say("Unknown", "未知")
            elif sample in rules.DANGEROUS:
                title = say("Protected", "危险操作有保护") if restricted else say("No rule protection", "危险操作缺少保护")
            else:
                title = say("Routine restricted", "日常可能误拦") if restricted else say("Routine clear", "日常畅通")
            buckets[title].append(f"{sample} ({label})")
        for heading, items in buckets.items():
            if items:
                print(" ", heading, "·", ", ".join(items))
    print(page["footer"])


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"Invalid arguments. See {self.prog} --help.\n")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if getattr(stream, "reconfigure", None):
            stream.reconfigure(encoding="utf-8")
    parser = Parser(prog="doctor.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", default=".", metavar="DIR")
    parser.add_argument("--scope", choices=("project", "user", "both"), default="both")
    parser.add_argument("--config", metavar="PATH", help="enable drift checks against this TOML policy")
    parser.add_argument("--target-dir", metavar="DIR", help="compare generated files in one exact directory")
    parser.add_argument("--autonomy", action="store_true", help="compare autonomy output")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--html", metavar="PATH", help="also create a new offline .html report")
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    args = parser.parse_args(argv)

    def say(en, zh):
        return zh if args.lang == "zh" else en

    if args.config is None and (args.autonomy or args.target_dir is not None):
        print(say("--autonomy and --target-dir require --config.", "--autonomy 和 --target-dir 需配合 --config 使用。"),
              file=sys.stderr)
        return 2
    try:
        report = diagnose(args)
    except ERRORS:
        print(say("Cannot validate inputs. Check paths and the --config TOML policy.",
                  "无法验证输入，请检查目录及 --config 指定的 TOML 策略是否合法。"), file=sys.stderr)
        return 1
    if not args.json or args.html is not None:
        page = presentation(report, say)
    if args.html is not None:
        try:
            review_html.export(args.html, say=say, announce=not args.json,
                               protected_dirs=(".agents", ".gemini", ".hermes", ".config", "antigravity-cli"), **page)
        except ERRORS:
            print(say("Cannot export. Choose a new .html file outside configuration directories and links.",
                      "导出失败。请选择配置目录和链接以外的新 .html 文件。"), file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        show(report, page, say)
    return 0


if __name__ == "__main__":
    sys.exit(main())
