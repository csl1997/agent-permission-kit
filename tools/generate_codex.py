#!/usr/bin/env python3
"""Translate agent-permission.toml into Codex rules, a profile snippet and a report.

Usage: python3 -B tools/generate_codex.py [--config agent-permission.toml] [--verbose]
(--config defaults to ./agent-permission.toml). Standard library only (Python 3.11 or newer). Prints three blocks to stdout
(rules text, TOML snippet for manual merge, coverage report) and writes
nothing. The report ends in one summary line; --verbose prints the advisory notes instead. Diagnostics name fields and indexes, never raw input values. The
design and its limits are in docs/adapters_codex.md.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_codex.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import datetime as dt
import json
import os
import re
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import permission_presets as PP  # noqa: E402
# Adapter-neutral helpers live in _common; every name stays importable from this module.
from _common import (  # noqa: E402,F401
    BROAD_NAMES, BROAD_ROOT, BUILTIN, BUILTIN_PREFIXES, CATEGORY_ID, CODE_EXEC, CODE_EXEC_VERSIONED,
    DEFAULT_CONFIG, ESCAPES, LABEL, MATCHERS, MAX_CONFIG, MODES, SELECTORS, VERBOSE_HELP, Failure, argvs,
    autonomy_result, block, code_exec_name, code_exec_warning, covering, has_control, hosts, learned_status,
    literal, overlaps, parse, read_config, reports, root_kind, root_report, safe, selectors, strings, summary_line,
)

PROFILE = "agent_permission_kit"
RULES_NAME = PROFILE + ".rules"
RANK = {"allow": 0, "prompt": 1, "forbidden": 2}
AUTO_KEYS = ("auto_review", "guardian_subagent")

GAP_REASONS = {
    "paths": "path selector: not translated (glob, precedence and per-effect semantics differ); advisory",
    "tools": "tool name: Codex rules match commands only; not enforced",
    "categories": "semantic category, not a command prefix: not translated; not enforced",
    "domains": "domain matcher of a category: not enforceable; not enforced",
}
FIXED_GAPS = (
    "mode semantics: strict's two confirmations and normal's single approval are advisory; "
    "Codex only shows its own native prompt for prompt rules.",
    "approval context, counts, approval_timeout_seconds and notify.on_timeout: not configured "
    "here; not enforced.",
    "learning (enabled, categories_opt_in, categories_excluded, suggestion_ttl_days): not enforced.",
    "temp classification: temp_file_patterns and disposable scratch checks are not translated; "
    "delete prefixes prompt even for temp files, and other deletion routes "
    "(editors, scripts, mv, find -delete) are not covered.",
    "git_push: only the argv prefix [git, push] matches; git -C, aliases and shell wrappers do not.",
    "no default-deny command allowlist: commands without a matching rule follow the sandbox and "
    "approval settings; this file does not restrict them.",
    "other tool integrations (MCP servers, browser, web search, editors, other agents) are not "
    "covered by command rules; not enforced.",
    "profile: ':workspace' keeps Codex's own runtime roots, temp roots and protections, and the "
    "roots listed here add to it. Network limits apply only to sandboxed commands. "
    "Paths, domains and tools categories remain soft guardrails.",
    "conflicts resolve conservatively as forbidden > prompt > allow; this is not parity with the "
    "core per-effect always_allow precedence. A built-in default prompt prefix that an owner "
    "always_allow prefix fully covers (same or shorter token prefix) is not emitted; explicit deny "
    "and explicit category matchers are never skipped, and a narrower allow cannot remove a broader prompt.",
    "file sandboxes that grant write access cannot distinguish a normal edit from a deletion in "
    "writable directories; not enforced.",
    "compatibility is provisional: only a generated normal-mode sample was accepted by codex-cli 0.160.1 "
    "'codex execpolicy check' (git push -> decision prompt, matchedPrefix [git, push]); TOML/profile "
    "activation and sandbox runtime remain unverified; see docs/adapters_codex.md.",
)


def autonomy_table(data):
    """(protect_control_plane, protect_instruction_files) flags; rejects auto_review/guardian_subagent and malformed [autonomy] tables."""
    table = data.get("autonomy")
    errs = []
    for where, scope in (("", data), ("autonomy.", table if isinstance(table, dict) else {})):
        for key in AUTO_KEYS:
            if key in scope:
                errs.append(f"{where}{key}: automatic approval review is not supported; approvals stay with the user")
        reviewer = scope.get("approvals_reviewer")
        if isinstance(reviewer, str) and reviewer.strip().lower() in AUTO_KEYS:
            errs.append(f"{where}approvals_reviewer: automatic approval review is not supported")
    return autonomy_result(table, errs, ("protect_control_plane", *AUTO_KEYS, "approvals_reviewer"))


# --- translation --------------------------------------------------------------


LEARNED_TEXT = {
    "invalid": "ignored: invalid or missing field (expires must be an unquoted offset date-time)",
    "expired": "expired (now >= expires): treated as absent; not emitted",
    "active": "valid but report-only: Codex rules have no automatic TTL, so exact and prefix "
    "entries are not emitted",
}


CODE_EXEC_NOTE = (
    "Codex still applies a matching forbidden or prompt rule (strictest decision wins), but a command allowed "
    "here runs outside the sandbox and the commands it starts are not checked against these rules."
)
ROOT_EFFECT = (
    "the profile adds it as a workspace root, so the sandbox may allow writes anywhere beneath it; "
    "review before merging."
)


CONTROL_PLANE = (
    "agent-permission.toml", "AGENTS.md", "CLAUDE.md", ".claude/settings.json", ".claude/settings.local.json",
    ".codex/rules", ".codex/config.toml",
)
GLOB_CHARS = re.compile(r"[*?\[\]{}]")
OPT_OUT = ("autonomy: control-plane protection disabled by [autonomy] protect_control_plane = false; sandboxed "
           "commands can then modify agent-permission.toml, AGENTS.md, CLAUDE.md, Claude settings and Codex rules and config")
# Left out of the read-only map under [autonomy] protect_instruction_files = false; Codex has no standalone
# instruction rules file to protect instead (.codex/rules holds command rules only).
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
INSTRUCTION_OPT_OUT = ("autonomy: [autonomy] protect_instruction_files = false: the generated control-plane protection "
                       "no longer marks AGENTS.md or CLAUDE.md read-only, so a user request for ordinary notes can edit "
                       "them; changing a permission rule block left there still needs the owner's live, direct approval "
                       "of the full diff (hard rule 1); a config.toml you already merged keeps any read-only entries it "
                       "has, so remove the ones this kit generated yourself if you want them editable; Codex has no standalone "
                       "instruction rules file to protect instead; keep the protection with "
                       "protect_instruction_files = true or add read-only entries for them manually")
INSTRUCTION_NO_EFFECT = ("autonomy: [autonomy] protect_instruction_files = false has no effect: "
                         "protect_control_plane = false wins, so the generated rules and snippet are unchanged")


def outside_acks(data, cfg):
    """Validated top-level codex_allow_outside_sandbox: exact always_allow command prefixes the owner accepts
    running outside the sandbox in sandboxed full."""
    errs = []
    acks = argvs(data.get("codex_allow_outside_sandbox"), "codex_allow_outside_sandbox", errs)
    if not errs:
        errs = [f"codex_allow_outside_sandbox[{i}]: must exactly match an always_allow.command_prefixes entry"
                for i, argv in enumerate(acks) if argv not in cfg.allow["command_prefixes"]]
    if errs:
        raise Failure(errs)
    return acks


def autonomy_translate(cfg, auto, explicit_net, unsandboxed):
    """(top-level snippet lines, report lines, filesystem table lines, danger). auto: presets, protect, paths,
    outside. explicit_net and unsandboxed are computed once by translate."""
    mode, report = cfg.mode, []
    report.append(f"autonomy: enabled for mode {mode}; generated keys are for manual merge and unverified at runtime")
    if unsandboxed and cfg.allow["command_prefixes"]:
        report.append(f"autonomy: {len(cfg.allow['command_prefixes'])} always_allow command prefix(es) ignored in full: "
                      "redundant because commands already run unsandboxed without approval; only forbidden rules "
                      "are emitted")
    if auto.outside and not (mode == "full" and not unsandboxed):
        report.append("autonomy: codex_allow_outside_sandbox: validated; used only when full keeps the workspace "
                      "sandbox; no effect here")
    if auto.presets:
        report.append(f"presets: {', '.join(auto.presets)}: validated; expected to be covered by the sandbox under "
                      "normal approval (pending verification); never translated to allow rules")
    if mode == "strict":
        report.append("autonomy: strict adds no profile keys and no sandbox or approval settings; the snippet is "
                      "comment-only and nothing is claimed as active; workspace roots and network domains are not applied")
        return ["# --autonomy strict: no profile keys are added; see the coverage report."], report, [], None
    if unsandboxed:
        report.append("autonomy: full with [autonomy] protect_control_plane = false and no explicit network settings "
                      "uses :danger-full-access with approval_policy never and only forbidden command rules: commands "
                      "run outside the sandbox with unrestricted filesystem writes and network access and can modify "
                      "agent-permission.toml, AGENTS.md, CLAUDE.md, Claude settings and Codex rules and config; native "
                      "unsandboxed full cannot protect the control plane; workspace roots and network domains are "
                      "not applied")
        if not auto.instruction:
            report.append(INSTRUCTION_NO_EFFECT)
        return ['default_permissions = ":danger-full-access"', 'approval_policy = "never"',
                'approvals_reviewer = "user"'], report, [], True
    head = [f'approval_policy = "{"on-request" if mode == "normal" else "never"}"', 'approvals_reviewer = "user"']
    if mode == "full":
        reasons = []
        if auto.protect:
            reasons.append("control-plane protection keeps the workspace sandbox so the read-only entries below apply")
        if explicit_net:
            reasons.append("fallback: explicit network settings keep the existing workspace network profile to "
                           "avoid silently widening network access")
        report.append("autonomy: full keeps the workspace profile instead of :danger-full-access: " + "; ".join(reasons))
    if not auto.protect:
        report.append(OPT_OUT)
        if not auto.instruction:
            report.append(INSTRUCTION_NO_EFFECT)
        return head, report, [], False
    relative = tuple(r for r in CONTROL_PLANE if auto.instruction or r not in INSTRUCTION_FILES)
    absolute, skipped = [], 0
    for p in dict.fromkeys(auto.paths):
        if os.path.isabs(p) and not GLOB_CHARS.search(p) and not has_control(p):
            absolute.append(p)
        else:
            skipped += 1
    tables = [f"[permissions.{PROFILE}.filesystem.\":workspace_roots\"]"]
    tables += [f'{literal(rel)} = "read"' for rel in relative]
    if absolute:
        tables += ["", f"[permissions.{PROFILE}.filesystem]"] + [f'{literal(p)} = "read"' for p in absolute]
    report.append(f"autonomy: control-plane protection adds {len(relative)} workspace-relative and "
                  f"{len(absolute)} absolute read-only filesystem entries (sandboxed commands only)")
    if not auto.instruction:
        report.append(INSTRUCTION_OPT_OUT)
    report.append("autonomy: a Claude settings wildcard (e.g. .claude/settings*.json) is not covered: filesystem globs "
                  "are unsupported by the v0.172.0 profile compiler and deny-read is too broad")
    if skipped:
        report.append(f"autonomy: {skipped} absolute path(s) unrepresentable (relative, glob-like or control "
                      "characters); not protected")
    return head, report, tables, False


def translate(cfg, now, autonomy=None):
    want, conflicts, covered, prompts, emitted, skipped = {}, set(), [], {}, {}, {}
    # Only full autonomy reads explicit_net; a present always_allow.domains key, even [], counts as a network policy.
    explicit_net = cfg.net_explicit or cfg.allow_domains_explicit or bool(cfg.deny["domains"])
    full_auto = autonomy is not None and cfg.mode == "full"
    unsandboxed = full_auto and not autonomy.protect and not explicit_net
    allow_items, full_notes = list(enumerate(cfg.allow["command_prefixes"])), []
    if unsandboxed:
        allow_items = []
    elif full_auto:
        # A native allow runs outside the sandbox, so every allow not fully covered by a forbidden prefix
        # bypasses the kept sandbox controls; only the owner's exact codex_allow_outside_sandbox choices pass.
        denies, unresolved, kept = cfg.deny["command_prefixes"], [], []
        for i, a in allow_items:
            if covering(a, denies) is None:
                (kept if a in autonomy.outside else unresolved).append((i, a))
        allow_items = kept
        if kept:
            full_notes.append("autonomy: codex_allow_outside_sandbox: "
                              + ", ".join(f"always_allow.command_prefixes[{i}]" for i, _ in kept)
                              + " emitted as allow by owner choice; all other commands stay sandboxed")
        if unresolved:
            kept_by = [w for w, on in (("control-plane read-only protection", autonomy.protect),
                                       ("explicit network policy", explicit_net)) if on]
            listed = ", ".join(f"[{i}] {safe(list(a))}" for i, a in unresolved)
            full_notes.append(
                f"conflict: Codex full always_allow.command_prefixes {listed}: a native allow rule runs the command "
                f"outside the sandbox, bypassing the kept {' and '.join(kept_by)}; not emitted (matching commands "
                "get no allow rule and are attempted under the kept sandbox policy without approval; execution is "
                "not guaranteed, since the sandbox may block their writes or network access). Options: keep the "
                "sandbox controls (remove the entry), or have the owner list an exact prefix in top-level "
                "codex_allow_outside_sandbox to accept running it outside the sandbox")
    allows = [a for _, a in allow_items]

    def add(argv, decision, source):
        old = want.get(argv)
        if old and old[0] != decision:
            conflicts.add(f"{safe(list(argv))}: {old[0]} ({old[1]}) vs {decision} ({source}); strictest kept")
        if old is None or RANK[decision] > RANK[old[0]]:
            want[argv] = (decision, source)

    for argv in cfg.deny["command_prefixes"]:
        add(argv, "forbidden", "always_deny")
    for argv in allows:
        add(argv, "allow", "always_allow")
    if cfg.mode != "full":
        for cid, matchers in cfg.cats.items():
            for argv in BUILTIN_PREFIXES.get(cid, ()):
                shown = f"built-in {cid} prefix {safe(' '.join(argv))}"
                j = covering(argv, allows)
                if j is None:
                    add(argv, "prompt", f"built-in {cid}")
                    prompts.setdefault(argv, shown)
                    emitted.setdefault(cid, {})[argv] = None
                else:
                    covered.append(f"conflict: {shown} is covered by always_allow.command_prefixes[{j}]; prompt not "
                                   "emitted (owner allow wins; an explicit deny is never skipped)")
                    skipped[cid] = skipped.get(cid, 0) + 1
            for i, argv in enumerate(matchers["command_prefixes"]):
                add(argv, "prompt", f"category {cid}")
                prompts.setdefault(argv, f"dangerous_categories.{cid}.matchers.command_prefixes[{i}]")
                emitted.setdefault(cid, {})[argv] = None
    overlap = overlaps(allows, {p: l for p, l in prompts.items() if want[p][0] == "prompt"}, "prompt",
                       lambda a: want.get(a, ("",))[0] == "allow")
    code_exec = code_exec_warning(cfg, [(i, a) for i, a in allow_items if want[a][0] == "allow"],
                                  CODE_EXEC_NOTE, [a for a, (d, _) in want.items() if d != "allow"])
    root_warning, basis = root_report(cfg, ROOT_EFFECT)
    applied = autonomy is None or not (cfg.mode == "strict" or unsandboxed)
    if not applied:
        root_warning, basis = [], []
    ordered = sorted(want.items(), key=lambda item: (-RANK[item[1][0]], item[0]))
    counts = {d: sum(1 for _, (x, _) in ordered if x == d) for d in RANK}
    rules = [
        f"# {RULES_NAME}",
        "# Generated by tools/generate_codex.py from agent-permission.toml; regenerate, do not edit.",
        "# Overlapping prefixes: Codex applies the most restrictive decision (forbidden > prompt > allow).",
        "# Commands without a matching rule are not restricted by this file.",
    ]
    for argv, (decision, _) in ordered:
        pattern = ", ".join(literal(token) for token in argv)
        rules.append(f'prefix_rule(pattern = [{pattern}], decision = "{decision}")')

    table = {}
    if cfg.network_mode == "allowlist":
        table = dict.fromkeys(cfg.allowlist, "allow")
        table.update(dict.fromkeys(cfg.deny["domains"], "deny"))
    # Keep denied entries for conflict diagnostics even when no proxy table is emitted.
    allowed_hosts = sum(decision == "allow" for decision in table.values())
    enabled = cfg.network_mode == "unrestricted" or allowed_hosts > 0
    snippet = [f'default_permissions = "{PROFILE}"', ""]
    if allowed_hosts:
        snippet += ["[features]", "network_proxy = true", ""]
    snippet += [f"[permissions.{PROFILE}]", 'extends = ":workspace"', ""]
    if cfg.roots:
        snippet += [f"[permissions.{PROFILE}.workspace_roots]"]
        snippet += [f"{json.dumps(r, ensure_ascii=False)} = true" for r in cfg.roots] + [""]
    snippet += [f"[permissions.{PROFILE}.network]", f"enabled = {str(enabled).lower()}", ""]
    if allowed_hosts:
        snippet += [f"[permissions.{PROFILE}.network.domains]"]
        snippet += [f'"{h}" = "{d}"' for h, d in table.items()]
    auto_report = []
    if autonomy is not None:
        head, auto_report, fs_tables, danger = autonomy_translate(cfg, autonomy, explicit_net, unsandboxed)
        if cfg.mode == "strict" or danger:
            snippet = head
        else:
            snippet[1:1] = head
            snippet += ["", *fs_tables]
    hosts_added, gaps = [], []
    if not applied:
        auto_report.append(f"network: {cfg.network_mode} not applied; no workspace profile generated")
        gaps += [f"always_deny.domains[{i}]: not enforced without a profile" for i in range(len(cfg.deny["domains"]))]
    elif cfg.network_mode == "unrestricted":
        origin = "" if explicit_net else " (network fields omitted)"
        auto_report.append(
            f"network: unrestricted{origin}: network.enabled = true, no proxy key or domain table; sandboxed "
            "commands get direct outbound network unless existing settings or managed policy restrict it "
            "(runtime unverified)")
        gaps += [f"always_deny.domains[{i}]: not enforced in unrestricted mode; enabling the proxy could "
                 "block unlisted hosts" for i in range(len(cfg.deny["domains"]))]
        hosts_added = [f"always_allow.domains[{i}]: redundant in unrestricted mode; no domain table"
                       for i in range(len(cfg.allow["domains"]))]
    elif cfg.network_mode == "offline":
        auto_report.append("network: offline: network.enabled = false for sandboxed commands only; "
                           "no proxy key or domain table")
    else:
        if allowed_hosts:
            auto_report.append(f"network: allowlist: {allowed_hosts} exact host(s) allowed through "
                               "features.network_proxy for sandboxed commands; runtime unverified")
        else:
            auto_report.append("network: allowlist: no proxy key or domain table")
            auto_report.append("WARNING: every allowed host is also denied. Falling back to "
                               "network.enabled = false for sandboxed commands.")
        hosts_added = [f"always_allow.domains[{i}]: also denied; deny wins" if table[h] == "deny" else
                       f"always_allow.domains[{i}]: exact host added to the profile network allowlist (sandboxed commands only)"
                       for i, h in enumerate(cfg.allow["domains"])]
        gaps = [f"network.allowed_domains[{i}]: also denied; deny wins" for i, h in enumerate(cfg.domains)
                if table[h] == "deny"]
    for name, section in (("always_allow", cfg.allow), ("always_deny", cfg.deny)):
        for key in ("paths", "tools", "categories"):
            gaps += [f"{name}.{key}[{i}] = {safe(v)}: {GAP_REASONS[key]}" for i, v in enumerate(section[key])]
    for cid, matchers in cfg.cats.items():
        for key in ("paths", "domains", "tools"):
            gaps += [f"dangerous_categories.{cid}.matchers.{key}[{i}] = {safe(v)}: {GAP_REASONS[key]}"
                     for i, v in enumerate(matchers[key])]
    categories = []
    for cid in cfg.cats:
        # Distinct prefixes of this category that are emitted as prompt after the strictest decision.
        requested = emitted.get(cid, {})
        n, k = sum(1 for a in requested if want[a][0] == "prompt"), skipped.get(cid, 0)
        if cfg.mode == "full":
            state = "no mode gate in full: no rules emitted; not enforced"
        elif n:
            state = f"{n} command prefix rule(s) -> prompt; other effects advisory"
        elif k or requested:
            state = "no prompt rule emitted; other effects advisory"
        else:
            state = "no command prefix: advisory only, not enforced"
        if k and cfg.mode != "full":
            state += f"; {k} built-in prefix(es) covered by owner allow, not emitted"
        categories.append(f"{cid}: {state}")

    learned = cfg.learned if isinstance(cfg.learned, list) else None
    if learned is None:
        notes = ["learned_rules: not a list; ignored"]
    else:
        notes = [f"learned_rules[{i}]: {LEARNED_TEXT[learned_status(e, now)]}" for i, e in enumerate(learned)]
    warnings = []
    if counts["allow"]:
        warnings.append(
            f"{counts['allow']} always_allow prefix rule(s) use decision allow: Codex runs these commands "
            "OUTSIDE the sandbox without a prompt, and permission profiles do not apply to them."
        )
    report = [f"mode: {cfg.mode}", f"rules: {counts['forbidden']} forbidden, {counts['prompt']} prompt, {counts['allow']} allow"]
    report += code_exec + root_warning
    report += [f"WARNING: {w}" for w in warnings]
    report += basis
    report += ["conflict: " + c for c in sorted(conflicts)] + covered + overlap + full_notes
    report += ["category " + c for c in categories]
    report += auto_report
    report += hosts_added
    report += ["not translated: " + g for g in gaps]
    report += notes
    # Every final snippet line is a blank, a comment, a [table] header or one key = value assignment; the
    # assignments (support keys included) are the emitted TOML settings.
    settings = sum(1 for line in snippet if line and not line.startswith(("#", "[")))
    full, brief = reports(report, FIXED_GAPS, f"{len(ordered)} command rule(s) and {settings} TOML setting(s)",
                          len(gaps))
    return SimpleNamespace(
        rules="\n".join(rules) + "\n", snippet="\n".join(snippet) + "\n",
        decisions={argv: decision for argv, (decision, _) in ordered},
        report=full, brief=brief, warnings=warnings,
    )


def build(path, now=None, autonomy=False, destinations=()):
    """destinations: absolute files the installer will write; the standalone generator cannot know them."""
    now = now or dt.datetime.now(dt.timezone.utc)
    return build_from_data(read_config(path), path, now, autonomy, destinations)


def build_from_data(data, path, now, autonomy, destinations):
    """Translate an already loaded policy snapshot with the installer's context."""
    auto = None
    if autonomy:
        protect, instruction = autonomy_table(data)
        try:
            presets = PP.validate_presets(data.get("presets"))
        except ValueError as exc:
            raise Failure([str(exc)]) from None
        home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
        paths = [os.path.abspath(path), *destinations, os.path.join(home, "config.toml"), os.path.join(home, "rules")]
        auto = SimpleNamespace(presets=presets, protect=protect, instruction=instruction, paths=paths)
    else:
        autonomy_table(data)
    cfg = parse(data, os.path.dirname(os.path.abspath(path)))
    if auto:
        auto.outside = outside_acks(data, cfg)
    return translate(cfg, now, auto)


def render(result, verbose=False):
    report = result.report if verbose else result.brief
    return "\n".join(
        (block("RULES", result.rules), block("TOML SNIPPET", result.snippet), block("COVERAGE REPORT", report))
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print Codex rules, profile snippet and coverage report.")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--autonomy", action="store_true", help="opt in to autonomy approval and filesystem keys for the TOML mode")
    parser.add_argument("--verbose", action="store_true", help=VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        result = build(args.config, autonomy=args.autonomy)
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    if getattr(sys.stdout, "reconfigure", None):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(render(result, args.verbose))
    for warning in result.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
