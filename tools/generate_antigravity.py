#!/usr/bin/env python3
"""Translate agent-permission.toml into an Antigravity CLI settings fragment and a report.

Usage: python3 -B tools/generate_antigravity.py [--config agent-permission.toml] [--autonomy] [--verbose]
Prints a JSON fragment (for `agy --settings` or manual merge) and a coverage report; writes nothing.
Omits "$schema" (rejected by agy 1.6.4 --settings). Never emits unsandboxed(...), hooks, or agentMode "auto".
Standard library only (Python 3.11+).
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_antigravity.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse, datetime as dt, json, os, re, unicodedata
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import permission_presets as PP  # noqa: E402

Failure, block = C.Failure, C.block
SETTINGS_NAME = "agent-permission-kit.antigravity.settings.json"
SCHEMA_URL = "https://antigravity.google/schemas/v1/settings.json"
LISTS, RANK = ("allow", "ask", "deny"), {"allow": 0, "ask": 1, "deny": 2}
PROTECTED_NAMES = frozenset({"settings.json", "settings.local.json", "mcp_config.json", "hooks.json", "keybindings.json", "config.json"})
PROTECTED_DIRS = frozenset({".gemini", "antigravity-cli", ".claude"})
CMD_WORD, WIN_DRIVE = re.compile(r"[\w./=:@+-]+"), re.compile(r"[A-Za-z]:")
GLOB_CHARS, PATH_FORBID = frozenset("*?[]{}"), frozenset('*?[]{}\\():"')
MCP_DOUBLE = re.compile(r"^mcp__([A-Za-z0-9][A-Za-z0-9_-]*)__([A-Za-z0-9][A-Za-z0-9_-]*|\*)$", re.ASCII)
MCP_SLASH = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9][A-Za-z0-9_-]*|\*)$", re.ASCII)
RULE_RE = re.compile(r"^(command|read_file|write_file|read_url|execute_url|mcp)\(([^()\x00-\x1f\x7f]+)\)$")
LEARNED_KEYS = {"argv", "match", "expires"}
LEARNED_TEXT = {
    "invalid": "ignored: invalid or missing field, or unknown key; not emitted",
    "expired": "expired (now >= expires): treated as absent; not emitted",
    "active": "valid but report-only: standing allow rules have no automatic expiry; never emitted",
}
CONTROL_PLANE = ("agent-permission.toml", ".agents/rules/agent-permission.md", ".agents/hooks.json", f".agents/{SETTINGS_NAME}", SETTINGS_NAME)
INSTRUCTION_FILES = ("AGENTS.md", "GEMINI.md", "CLAUDE.md")
AUTO_REFUSAL = "agentMode auto is not generated: auto mode delegates approval outside the sandbox to an AI evaluator, and this kit keeps a human in the approval loop (hard rule 2); choose normal or full through the mode field"
CODE_EXEC_NOTE = "Antigravity still applies matching deny or ask rules (deny > ask > allow), but commands and file changes started indirectly by that program are not checked against these rules."
ROOT_EFFECT = "root-relative path selectors are anchored to it, so they apply recursively beneath it; review before loading."
FIXED_GAPS = (
    "native precedence (documented, not runtime-tested): deny > ask > allow; identical entries collapse to the strictest decision; a built-in ask prefix covered by a translatable owner always_allow prefix is omitted.",
    "mode & semantic categories: strict's two confirmations, normal's single approval, and categories without explicit matchers stay rule text. full emits no ask entries.",
    "untranslated fields: approval context, approval_timeout_seconds, notify.on_timeout, learning, learned_rules and temp_file_patterns are not enforced; delete prefixes ask for temp files too.",
    "paths & commands: read_file/write_file target literal files or recursive dirs (globs omitted); POSIX command(prefix) matches leading tokens (wrappers, aliases, exact-match guards and Windows differ).",
    "web/sandbox: read_url(host) feeds sandbox egress when sandbox is on; unsandboxed(...), hooks and $schema are omitted (agy 1.6.4 --settings rejects $schema as an unknown setting).",
    "compatibility is provisional: schema and --settings parsing were checked offline on agy 1.6.4; authenticated runtime enforcement and Project/Shared scope merging remain pending.",
)

plural = lambda n, one, many: f"{n} {one if n == 1 else many}"
_bad_chars = lambda text: any(unicodedata.category(c) in ("Zl", "Zp") or unicodedata.category(c)[0] == "C" for c in text)
cmd_ok = lambda argv: bool(argv) and not argv[0].startswith("regex:") and all(CMD_WORD.fullmatch(t) for t in argv)
cmd_entry = lambda argv: f"command({' '.join(argv)})"
join_root = lambda base, rel: ("/" + rel) if base == "/" else (base.rstrip("/") + "/" + rel)


def valid_rule(entry):
    """True only for strict Antigravity action(target) syntax without unsandboxed or accidental regex:."""
    m = RULE_RE.fullmatch(entry)
    if not m:
        return False
    action, target = m.groups()
    return target == target.strip() and not _bad_chars(target) and (action != "command" or not target.startswith("regex:"))


def read_source(path):
    """Parsed TOML of a safe regular .toml file outside Antigravity/Claude settings locations."""
    full = C.clean_path(path)
    parts = {p.lower() for p in Path(full).parts}
    if not full.lower().endswith(".toml") or PROTECTED_DIRS & parts or PROTECTED_NAMES & parts:
        raise Failure(["config: must be a .toml file outside any .gemini, antigravity-cli, .claude or settings location"])
    try:
        missing = C.check_chain(os.path.dirname(full)) is not None or not os.path.lexists(full)
        raw = None if missing else C.inspect(full, limit=C.MAX_CONFIG, what="config")[0]
    except OSError:
        missing, raw = False, None
    if raw is None:
        msg = ('config: unreadable (file not found; copy templates/agent-permission.example.toml to '
               'agent-permission.toml and set workspaces = ["."] first)' if missing else "config: unreadable")
        raise Failure([msg])
    return C.load_toml(raw)


def _split_path(raw):
    if WIN_DRIVE.match(raw) or "\\" in raw:
        return None, None, "Windows path is not supported"
    if raw in ("/", "~/"):
        return raw, [], None
    if raw.startswith("~/"):
        head, rest = "~/", raw[2:]
    elif raw.startswith(("~", "//")):
        return None, None, "ambiguous anchor"
    else:
        head, rest = ("/", raw[1:]) if raw.startswith("/") else (None, raw)
    parts = rest.rstrip("/").split("/") if rest.rstrip("/") else []
    if not parts or any(p in (".", "..") for p in parts):
        return None, None, "empty, traversal or current-directory component"
    if not all(p and p == p.strip() and not _bad_chars(p) and not (PATH_FORBID & set(p)) for p in parts):
        return None, None, "edge whitespace, control/format character or reserved delimiter in path"
    return head, parts, None


def norm_root(root):
    head, parts, err = _split_path(root)
    return None if (err or head is None) else ((head[:-1] or "/") if not parts else head + "/".join(parts))


def control_root(root):
    """Use the same spelling as exact installer files for local drive paths only."""
    if os.name == "nt" and WIN_DRIVE.match(root):
        tail = norm_root(root[2:].replace("\\", "/"))
        return root[:2] + tail if tail else None
    return norm_root(root)


def path_targets(value, roots):
    """(literal paths, reason); glob patterns and unsafe forms are omitted, never guessed."""
    if value.startswith("!"):
        return [], "gitignore negation is not supported"
    if any(c in GLOB_CHARS for c in value):
        return [], "glob pattern is not supported by Antigravity path rules (use a plain directory path without /** to match recursively)"
    head, parts, err = _split_path(value)
    if err:
        return [], err
    if not parts:
        return [head], None
    joined = "/".join(parts)
    return ([head + joined], None) if head is not None else (
        ([join_root(r, joined) for r in roots], None) if roots else ([], "no supported workspace root to anchor to"))


def entries_for(key, value, roots, decision):
    """(native rule strings, reason); every emitted rule is checked against valid_rule()."""
    if key == "command_prefixes":
        entries, reason = ([cmd_entry(value)], None) if cmd_ok(value) else ([], "command token outside safe literal set (or starts with regex:)")
    elif key == "paths":
        targets, reason = path_targets(value, roots)
        entries = [f"{act}({t})" for t in targets for act in ("read_file", "write_file")]
    elif key == "domains":
        host = C.hosts([value], "domain", [])
        acts = ("read_url",) if decision == "allow" else ("read_url", "execute_url")
        entries, reason = ([f"{a}({host[0]})" for a in acts], None) if host else ([], "not an exact valid DNS domain")
    elif key == "tools":
        if (m := MCP_DOUBLE.fullmatch(value) or MCP_SLASH.fullmatch(value)):
            entries, reason = [f"mcp({m.group(1)}/{m.group(2)})"], None
        elif value == "mcp__*":
            if decision in ("deny", "ask"):
                entries, reason = ["mcp(*)"], None
            else:
                return [], "mcp__* is supported in deny/ask only, not allow"
        elif value.lower().startswith("mcp__") and "__" not in value[5:] and re.fullmatch(r"[A-Za-z0-9_-]+", value[5:]):
            return [], "bare server-level MCP name; write mcp__server__* or server/* explicitly"
        else:
            return [], "not a supported MCP tool selector (use mcp__server__tool, mcp__server__*, server/tool or server/*)"
    else:
        return [], "semantic category: no native matcher"
    return (entries, reason) if all(valid_rule(e) for e in entries) else ([], "failed strict action(target) validation")


def autonomy_table(data):
    """(protect_control_plane, protect_instruction_files) flags; refuses agentMode auto (hard rule 2)."""
    table = data.get("autonomy")
    errs = [f"{prefix}{key}: {AUTO_REFUSAL}"
            for prefix, src in (("", data), ("autonomy.", table if isinstance(table, dict) else {}))
            for key in ("agentMode", "defaultMode")
            if isinstance(src.get(key), str) and src[key].strip().lower() == "auto"]
    return C.autonomy_result(table, errs, ())


def _apply_autonomy(cfg, ctx, wanted, used_roots, gaps, warn_out, auto_report):
    protect, instructions = ctx.protect, getattr(ctx, "instructions", True)
    auto_report.append(f"autonomy: enabled for mode {cfg.mode}; runtime behavior of generated keys is pending")
    if cfg.mode == "strict":
        auto_report.append("autonomy: strict adds no settings keys beyond permissions")
        return {}, wanted
    top = {"agentMode": "accept-edits", "toolPermission": "proceed-in-sandbox" if cfg.mode == "normal" else "always-proceed",
           "enableTerminalSandbox": cfg.mode == "normal" or protect}
    if protect:
        bases = dict.fromkeys(base for r in [*cfg.roots, ctx.cwd] if r and (base := control_root(r)))
        denied = {e for b in bases for n in CONTROL_PLANE + (INSTRUCTION_FILES if instructions else ())
                  if valid_rule(e := f"write_file({join_root(b, n)})")}
        used_roots.update(r for _, r, _ in cfg.root_info if norm_root(r))
        for extra in (ctx.config, ctx.destination, getattr(ctx, "user_settings", None)):
            if extra and valid_rule(e := f"write_file({extra})"):
                denied.add(e)
            elif extra:
                gaps.append("control-plane protection for an exact file path: unrepresentable path; omitted")
        for entry in denied:
            wanted.setdefault(entry, {})["control plane"] = "deny"
        inst = "AGENTS.md, GEMINI.md, CLAUDE.md, " if instructions else ""
        auto_report.append(f"autonomy: control-plane protection adds {len(denied)} write_file deny entries ({inst}agent-permission.toml, .agents/rules/agent-permission.md, .agents/hooks.json and settings paths)")
        if not instructions:
            auto_report.append("autonomy: [autonomy] protect_instruction_files = false: AGENTS.md, GEMINI.md and CLAUDE.md are left editable; .agents/rules/agent-permission.md stays protected")
    else:
        warn_out.append("autonomy: control-plane protection disabled by [autonomy] protect_control_plane = false; the agent may edit its own permission files")
        auto_report.append("autonomy: control-plane protection is off" + ("; terminal sandbox is disabled in unprotected full" if cfg.mode == "full" else ""))
        if not instructions:
            auto_report.append("autonomy: [autonomy] protect_instruction_files = false has no effect: protect_control_plane = false wins")
    if cfg.mode == "full":
        wanted = {e: {s: d for s, d in by.items() if d == ("deny" if "deny" in by.values() else "allow")}
                  for e, by in wanted.items() if "deny" in by.values() or (protect and e.startswith("read_url(") and "allow" in by.values())}
        auto_report.append("autonomy: protected full keeps deny rules and read_url allowlist for sandbox; other allows dropped"
                           if protect else "autonomy: unprotected full keeps deny rules only; allow and ask are dropped")
    return top, wanted


def translate(cfg, now, presets=(), autonomy=False, context=None):
    ctx = context or SimpleNamespace(config=None, cwd=None, destination=None, user_settings=None, protect=True, instructions=True)
    wanted, gaps, catn, skipped, covered, prompts = {}, [], {}, {}, [], {}
    unemitted, used_roots, warn_out, auto_report, broad_allows = [], set(), [], [], []
    allows = cfg.allow["command_prefixes"]
    labels = {cid: cid if cid in C.BUILTIN else f"custom entry {i}" for i, cid in enumerate(cfg.cats)}
    where = lambda cid: f"dangerous_categories.{cid}" if cid in C.BUILTIN else f"dangerous_categories[{labels[cid]}]"

    roots, seen_roots = [], set()
    for i, root, kind in cfg.root_info:
        if root not in seen_roots:
            seen_roots.add(root)
            if (norm := norm_root(root)):
                roots.append(norm)
            else:
                gaps.append(f"workspaces[{i}]: root form cannot be anchored{' (drive root)' if kind == 'broad' else ''}; root-relative selectors skip it; not enforced")
    roots = list(dict.fromkeys(roots))
    drop_allow, drop_non_url = autonomy and cfg.mode == "full" and not ctx.protect, autonomy and cfg.mode == "full" and ctx.protect

    def emit(name, key, i, value, decision, source):
        entries, reason = entries_for(key, value, roots, decision)
        if entries and key == "paths" and not value.startswith(("~", "/")):
            used_roots.update(r for _, r, _ in cfg.root_info if norm_root(r))
        if reason:
            gaps.append(f"{name}.{key}[{i}]: {reason}; omitted; not enforced")
            unemitted.append(f"{name}.{key}[{i}]")
        elif decision == "allow" and (drop_allow or (drop_non_url and key != "domains")):
            unemitted.append(f"{name}.{key}[{i}]")
        elif decision == "allow" and ((key == "tools" and value.endswith("*")) or (key == "paths" and value in ("/", "~/"))):
            broad_allows.append((f"{name}.{key}[{i}]", entries))
        for entry in entries:
            wanted.setdefault(entry, {})[source] = decision
        return entries

    for name, dec, sels in (("always_deny", "deny", cfg.deny), ("always_allow", "allow", cfg.allow)):
        for key in C.SELECTORS:
            for i, val in enumerate(sels[key]):
                emit(name, key, i, val, dec, name)
    for i, host in enumerate(cfg.domains):
        if valid_rule(e := f"read_url({host})"):
            wanted.setdefault(e, {})["network.allowed_domains"] = "allow"
            if drop_allow:
                unemitted.append(f"network.allowed_domains[{i}]")
    unemitted += [f"presets.{p}" for p in presets]

    if cfg.mode == "full":
        unemitted += [f"{where(c)}.matchers.{k}[{i}]" for c, m in cfg.cats.items() for k in C.MATCHERS for i in range(len(m[k]))]
    else:
        for cid, matchers in cfg.cats.items():
            for argv in C.BUILTIN_PREFIXES.get(cid, ()):
                shown = f"built-in {cid} prefix {C.safe(' '.join(argv))}"
                if (j := C.covering(argv, allows, cmd_ok)) is None:
                    e = cmd_entry(argv)
                    wanted.setdefault(e, {})[f"category {cid}"] = "ask"
                    prompts.setdefault(argv, shown)
                    catn.setdefault(cid, {})[e] = None
                else:
                    covered.append(f"conflict: {shown} is covered by always_allow.command_prefixes[{j}]; ask not emitted (owner allow wins; an explicit deny is never skipped)")
                    skipped[cid] = skipped.get(cid, 0) + 1
            for key in C.MATCHERS:
                for i, val in enumerate(matchers[key]):
                    entries = emit(f"{where(cid)}.matchers", key, i, val, "ask", f"category {labels[cid]}")
                    catn.setdefault(cid, {}).update(dict.fromkeys(entries))
                    if key == "command_prefixes" and entries:
                        prompts.setdefault(val, f"{where(cid)}.matchers.command_prefixes[{i}]")

    top, wanted = _apply_autonomy(cfg, ctx, wanted, used_roots, gaps, warn_out, auto_report) if autonomy else ({}, wanted)
    final = {entry: max(by.values(), key=RANK.get) for entry, by in wanted.items()}
    assert all(valid_rule(e) for e in final), "internal error: invalid Antigravity rule emitted"
    perms = {key: sorted(e for e, d in final.items() if d == key) for key in LISTS}
    snippet = json.dumps({**top, "permissions": perms}, indent=2, ensure_ascii=True) + "\n"

    is_allow = lambda a: cmd_ok(a) and final.get(cmd_entry(a)) == "allow"
    overlap = C.overlaps(allows, {p: l for p, l in prompts.items() if final.get(cmd_entry(p)) == "ask"}, "ask", is_allow)
    stricter = [a for a in (*cfg.deny["command_prefixes"], *prompts) if cmd_ok(a) and final.get(cmd_entry(a)) in ("ask", "deny")]
    code_exec = C.code_exec_warning(cfg, [(i, a) for i, a in enumerate(allows) if is_allow(a)], CODE_EXEC_NOTE, stricter)
    root_warning, basis = C.root_report(cfg, ROOT_EFFECT, norm_root)
    conflicts = sorted({"conflict: identical entry requested as " + " vs ".join(sorted(f"{d} by {s}" for s, d in by.items())) + "; strictest kept"
                        for by in wanted.values() if len(set(by.values())) > 1})
    categories = []
    for cid in cfg.cats:
        n, k = sum(1 for e in catn.get(cid, {}) if final.get(e) == "ask"), skipped.get(cid, 0)
        state = ("no mode ask in full: no entries emitted; not enforced" if cfg.mode == "full"
                 else f"{plural(n, 'ask entry', 'ask entries')} from built-in prefixes and matchers; other effects advisory" if cid in C.BUILTIN_PREFIXES
                 else (f"semantic effect advisory; {plural(n, 'explicit matcher entry', 'explicit matcher entries')} -> ask (partial)" if n else "semantic effect with no explicit matcher: nothing emitted; not enforced") if cid in C.BUILTIN
                 else (f"{plural(n, 'ask entry', 'ask entries')} from matchers; other effects advisory" if n else "no expressible matcher: nothing emitted; not enforced"))
        categories.append(f"category {labels[cid]}: {state}" + (f"; {plural(k, 'built-in prefix', 'built-in prefixes')} covered by owner allow, not emitted" if k and cfg.mode != "full" else ""))
    network = [f"network.allowed_domains[{i}]: " + ("also denied; deny wins" if final.get(f"read_url({h})") == "deny"
               else "emitted as read_url allow (feeds sandbox egress when sandbox is enabled)" if final.get(f"read_url({h})") == "allow"
               else "overridden by ask" if final.get(f"read_url({h})") == "ask"
               else "dropped in unprotected full") for i, h in enumerate(cfg.domains)]
    if top.get("enableTerminalSandbox"):
        boundary = ("terminal sandbox normally blocks outbound access except for read_url grants, "
                    "which can include subdomains; other grants and unsandboxed commands may still allow access")
    elif drop_allow:
        boundary = "terminal sandbox disabled in unprotected full; URL allows dropped"
    else:
        boundary = "terminal sandbox unchanged; read_url grants can expand sandbox access when enabled"
    network.append(f"network: {cfg.network_mode}: {boundary}; no global egress guarantee; runtime pending")
    if cfg.deny["domains"]:
        network.append("always_deny.domains: read_url and execute_url deny rules do not guarantee "
                       "a terminal network block")
    if isinstance(cfg.learned, list):
        notes = [f"learned_rules[{i}]: {LEARNED_TEXT[C.learned_status(e, now) if not (isinstance(e, dict) and set(e) - LEARNED_KEYS) else 'invalid']}" for i, e in enumerate(cfg.learned)]
        unemitted += [f"learned_rules[{i}]" for i in range(len(cfg.learned))]
    else:
        notes, unemitted = ["learned_rules: not a list; ignored"], unemitted + ["learned_rules"]

    counts = {key: len(perms[key]) for key in LISTS}
    warnings = ([f"{plural(counts['allow'], 'allow entry', 'allow entries')}: allow rules auto-approve matching actions and may expand sandbox file or network access."] if counts["allow"] else [])
    report = [f"mode: {cfg.mode}", f"entries: {counts['deny']} deny, {counts['ask']} ask, {counts['allow']} allow", *auto_report]
    if presets:
        report.append(f"presets: {', '.join(presets)}: validated; honored by the Claude Code generator only, not emitted here")
    report += code_exec + root_warning + [f"WARNING: {w}" for w in warnings]
    if (active_broad := [lbl for lbl, es in broad_allows if any(final.get(e) == "allow" for e in es)]):
        report.append(f"WARNING: broad allow rules: {', '.join(active_broad)}; review before loading.")
    report += basis + conflicts + covered + overlap + categories + ["not translated: " + g for g in gaps] + network + notes
    seen_unused = set()
    for i, root, _ in cfg.root_info:
        if norm_root(root) and root not in used_roots and root not in seen_unused:
            seen_unused.add(root)
            report.append(f"workspaces[{i}]: not used by any generated entry or key; not enforced")
            unemitted.append(f"workspaces[{i}]")
    full, brief = C.reports(report, FIXED_GAPS, plural(sum(counts.values()), "permission entry", "permission entries"), len(gaps), len(unemitted))
    return SimpleNamespace(snippet=snippet, report=full, brief=brief, warnings=warnings + warn_out)


def build(path, now=None, autonomy=False, destination=None):
    """destination: the exact file the installer writes; the standalone generator cannot know it."""
    now, data = now or dt.datetime.now(dt.timezone.utc), read_source(path)
    return build_from_data(data, path, now, autonomy, destination, os.getcwd())


def build_from_data(data, path, now, autonomy, destination, cwd):
    """Translate an already loaded policy snapshot with the installer's context."""
    try:
        presets = PP.validate_presets(data.get("presets"))
    except ValueError as exc:
        raise Failure([str(exc)]) from None
    protect, instructions = autonomy_table(data)
    home = os.path.expanduser("~")
    user_settings = os.path.join(home, ".gemini", "antigravity-cli", "settings.json").replace("\\", "/") if autonomy and os.path.isabs(home) else None
    ctx = SimpleNamespace(config=os.path.abspath(path).replace("\\", "/"), cwd=cwd.replace("\\", "/"),
                          destination=destination.replace("\\", "/") if destination else None,
                          user_settings=user_settings, protect=protect, instructions=instructions)
    return translate(C.parse(data, os.path.dirname(os.path.abspath(path))), now, presets, autonomy=autonomy, context=ctx)


def render(result, verbose=False):
    return "\n".join((block("JSON SNIPPET", result.snippet), block("COVERAGE REPORT", result.report if verbose else result.brief)))


def main(argv=None):
    C.cli_output()
    parser = argparse.ArgumentParser(description="Print an Antigravity CLI settings fragment and coverage report.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--autonomy", action="store_true", help="emit agentMode, toolPermission, sandbox and control-plane denies")
    parser.add_argument("--verbose", action="store_true", help=C.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        result = build(args.config, autonomy=args.autonomy)
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(render(result, args.verbose))
    for warning in result.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
