#!/usr/bin/env python3
"""Print a Hermes policy snapshot, manual YAML merge example and static coverage."""

import sys

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer required")
sys.dont_write_bytecode = True

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import hermes_gate as gate  # noqa: E402
import permission_presets as PP  # noqa: E402

POLICY_NAME = gate.POLICY_NAME
GATE = Path(gate.__file__).absolute()
INSTRUCTIONS = ("AGENTS.md", "AGENTS.override.md", ".hermes.md", "HERMES.md", "CLAUDE.md", "GEMINI.md")
RESERVED = {"config.yaml", "config.yml", ".env", "shell-hooks-allowlist.json", POLICY_NAME}
NOTES = (
    "Hermes v1.0.0 source reviewed statically. Runtime verification pending.",
    "Merge config.yaml by hand after reviewing the full diff. First registration requires terminal confirmation.",
    "Hard rules 1, 2 and 3 and strict double confirmation remain rule text.",
    "Delete prefixes also ask for temporary files when gated. Full mode omits ask rules.",
    "approvals.mode: off and --yolo skip approve but do not bypass block.",
    "Precedence is deny > allow > ask. An empty response leaves other Hermes checks in effect.",
)
ADVISORIES = (
    "Lightweight prefix checks run per command segment. Unresolved dynamic or complex shell syntax "
    "is left to Hermes native approval checks.",
    "Native deny globs match command text. Quoting and spacing may differ from token matching.",
    "Protected paths cover write_file and patch only. They do not sandbox terminal commands.",
    "Network access, workspace boundaries, learning, notifications and approval timeouts stay advisory.",
)


def check_path(path):
    parts = {p.lower() for p in Path(path).parts}
    if RESERVED & parts or any(p.startswith(".env.") or p.endswith(".md") for p in parts):
        raise C.Failure(["Hermes: reserved file location refused"])


def read_source(path):
    full = Path(C.clean_path(os.fspath(path)))
    check_path(full)
    if full.suffix.lower() != ".toml" or {".claude", ".gemini", "antigravity-cli", ".hermes"} & {
            p.lower() for p in full.parts}:
        raise C.Failure(["config: expected a .toml outside platform settings"])
    if C.check_chain(full.parent) is not None:
        raise C.Failure(["config: missing directory"])
    raw, _ = C.inspect(full, limit=C.MAX_CONFIG)
    if raw is None:
        raise C.Failure(["config: missing file"])
    return C.load_toml(raw)


def tool_name(value):
    if "/" in value:
        parts = value.split("/")
    elif value.startswith("mcp__"):
        parts = value[5:].split("__")
    else:
        return value if gate.valid_tool(value) else None
    if len(parts) != 2 or not gate.MCP_PART.fullmatch(parts[0]):
        return None
    if parts[1] != "*" and not gate.MCP_PART.fullmatch(parts[1]):
        return None
    name = "mcp_" + "_".join(parts)
    return name if gate.valid_tool(name) else None


def yaml_snippet(policy, destination):
    # WORD excludes glob metacharacters. Match the bare command and its arguments separately.
    globs = []
    for argv in policy["deny"]["command_prefixes"]:
        prefix = " ".join(argv)
        globs.extend((prefix, prefix + " *"))
    if os.name == "nt":
        command = subprocess.list2cmdline(["python", "-B", GATE.as_posix(), "--policy", Path(destination).as_posix()])
    else:
        command = shlex.join(["python3", "-B", str(GATE), "--policy", destination])
    return "\n".join([
        "approvals:", "  mode: manual", "  cron_mode: deny", "  single_query_mode: deny",
        "  unattended_mode: deny", *(["  deny:"] + ["    - " + json.dumps(g) for g in globs] if globs else []),
        "hooks:", "  pre_tool_call:", "    - command: " + json.dumps(command, ensure_ascii=False),
        "      timeout: 15", "      fail_closed: true", "",
    ])


class UnsupportedRoot(C.Failure):
    """A valid policy root cannot be protected on this host."""


def protected_paths(cfg, source, destination, cwd, home, instructions):
    paths = {source, destination, str(GATE), str(GATE.with_name("_common.py")),
             os.path.join(home, ".hermes", "config.yaml"),
             os.path.join(home, ".hermes", "shell-hooks-allowlist.json")}
    for root in [*cfg.roots, cwd]:
        if root.startswith("~/"):
            root = os.path.join(home, root[2:])
        if not Path(root).is_absolute():
            raise UnsupportedRoot(["autonomy: unsupported workspace root"])
        controls = (C.DEFAULT_CONFIG, gate.POLICY_REL, POLICY_NAME, "tools/hermes_gate.py", "hermes_gate.py")
        for name in controls + (INSTRUCTIONS if instructions else ()):
            paths.add(os.path.join(root, name))
    return sorted({os.path.normpath(p) for p in paths})


def build_from_data(data, path, now=None, autonomy=False, destination=None, cwd=None):
    source = C.clean_path(os.fspath(path))
    cwd = os.path.abspath(cwd or os.getcwd())
    home = C.home_directory()
    destination = C.clean_path(os.fspath(destination or os.path.join(cwd, gate.POLICY_REL)))
    cfg = C.parse(data, os.path.dirname(source))
    protect, instructions = C.autonomy_result(data.get("autonomy"), [], ())
    try:
        PP.validate_presets(data.get("presets"))
    except ValueError as exc:
        raise C.Failure([str(exc)]) from None
    policy = {"schema_version": 1, "mode": cfg.mode, "protected_paths": []}
    gaps, warnings = [], []
    if autonomy and protect:
        if not Path(home).is_absolute():
            raise C.Failure(["autonomy: absolute home directory required"])
        policy["protected_paths"] = protected_paths(cfg, source, destination, cwd, home, instructions)
    elif autonomy:
        warnings.append("autonomy: control-plane protection disabled by policy")

    def translate(action, groups):
        commands, tools = {}, {}
        for label, group in groups:
            for field, values in group.items():
                for i, value in enumerate(values):
                    if field == "command_prefixes" and gate.valid_prefix(value):
                        commands[value] = None
                    elif field == "tools" and (name := tool_name(value)):
                        tools[name] = None
                    else:
                        gaps.append(f"not translated: {label}.{field}[{i}] (unsupported selector or syntax)")
        policy[action] = {"command_prefixes": [list(v) for v in commands], "tools": list(tools)}

    translate("deny", [("always_deny", cfg.deny)])
    translate("allow", [("always_allow", cfg.allow)])
    groups = []
    for i, (cid, matchers) in enumerate(cfg.cats.items()):
        label = f"dangerous_categories[{i}]"
        if cfg.mode == "full":
            continue
        defaults = C.BUILTIN_PREFIXES.get(cid, ())
        if not defaults and not any(matchers.values()):
            gaps.append(f"not translated: {label} (no explicit matcher)")
        groups.extend([(label, {"command_prefixes": defaults}), (label + ".matchers", matchers)])
    translate("ask", groups)
    for field in ("network", "learned_rules", "temp_file_patterns", "codex_allow_outside_sandbox",
                  "presets", "learning", "notify", "approval_timeout_seconds"):
        if data.get(field):
            gaps.append(f"not translated: {field} (manual review)")
    warnings.extend(C.code_exec_warning(cfg, enumerate(cfg.allow["command_prefixes"]),
                                        "Review the scope of the hook exception.", cfg.deny["command_prefixes"]))
    lines = [f"mode: {cfg.mode}", f"protected paths: {len(policy['protected_paths'])}"]
    count = 0
    for action in gate.ACTIONS:
        commands, tools = policy[action]["command_prefixes"], policy[action]["tools"]
        count += len(commands) + len(tools)
        lines.append(f"{action}: {len(commands)} command prefixes, {len(tools)} MCP selectors")
    report, brief = C.reports([*lines, *gaps, *NOTES], ADVISORIES, count, len(gaps))
    snippet = json.dumps(policy, indent=2, sort_keys=True) + "\n"
    try:
        gate.parse_policy(snippet.encode())
    except ValueError:
        raise C.Failure(["generated policy is invalid or too large"]) from None
    return SimpleNamespace(snippet=snippet, yaml=yaml_snippet(policy, destination),
                           report=report, brief=brief, warnings=warnings)


def build(path, now=None, autonomy=False, destination=None, cwd=None):
    return build_from_data(read_source(path), path, now, autonomy, destination, cwd)


def render(result, verbose=False):
    return "\n".join((C.block("POLICY JSON", result.snippet), C.block("CONFIG.YAML SNIPPET", result.yaml),
                      C.block("COVERAGE REPORT", result.report if verbose else result.brief)))


def main(argv=None):
    C.cli_output()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", default=C.DEFAULT_CONFIG)
    parser.add_argument("--autonomy", action="store_true")
    parser.add_argument("--verbose", action="store_true", help=C.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        result = build(args.config, autonomy=args.autonomy)
    except C.Failure as exc:
        print(*exc.errors, sep="\n", file=sys.stderr)
        return 1
    except OSError:
        print("Cannot read configuration.", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print("WARNING:", warning, file=sys.stderr)
    print(render(result, args.verbose))
    return 0


if __name__ == "__main__":
    sys.exit(main())
