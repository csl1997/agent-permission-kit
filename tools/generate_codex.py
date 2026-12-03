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
import stat
import tomllib
import unicodedata
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import permission_presets as PP  # noqa: E402

PROFILE = "agent_permission_kit"
RULES_NAME = PROFILE + ".rules"
MODES = ("strict", "normal", "full")
BUILTIN = ("delete_non_temp", "git_push", "external_message", "payment")
SELECTORS = ("command_prefixes", "paths", "domains", "tools", "categories")
MATCHERS = SELECTORS[:4]
# Command names only; nothing is executed. Built-ins without an entry
# (external_message, payment) have no command prefix.
BUILTIN_PREFIXES = {
    "delete_non_temp": (("rm",), ("rmdir",), ("unlink",), ("git", "clean"), ("git", "rm")),
    "git_push": (("git", "push"),),
}
RANK = {"allow": 0, "prompt": 1, "forbidden": 2}
# Leading command names (or name plus subcommand) that run arbitrary code; matched on the
# base name of the first token, never on trailing tokens. Shared by both adapters.
CODE_EXEC = (
    ("python",), ("python3",), ("node",), ("bash",), ("sh",), ("zsh",), ("npx",), ("uv", "run"), ("make",),
    ("perl",), ("ruby",), ("deno",), ("bun",), ("pwsh",), ("powershell",), ("php",), ("lua",), ("env",), ("py",),
)
# Versioned interpreter names (python3.12) count as python3; exact digits only, so pyfake is not matched.
CODE_EXEC_VERSIONED = re.compile(r"python3\.[0-9]+", re.ASCII)
BROAD_ROOT = re.compile(r"/|~/|[A-Za-z]:[\\/]")
BROAD_NAMES = {"/": "filesystem root", "~/": "home directory"}
CATEGORY_ID = re.compile(r"[a-z][a-z0-9_]*", re.ASCII)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
DEFAULT_CONFIG = "agent-permission.toml"
MAX_CONFIG = 1 << 20
ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}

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
    "temp classification: temp_file_patterns and 'created in this task' are not translated; "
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


class Failure(Exception):
    """Fatal problems; messages name fields and indexes, never raw values."""

    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = list(errors)


def safe(value, limit=60):
    text = json.dumps(value, ensure_ascii=True)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def has_control(text, allowed=""):
    return any(unicodedata.category(c) in ("Cc", "Cs") and c not in allowed for c in text)


def literal(text):
    return '"' + "".join(ESCAPES.get(c, c) for c in text) + '"'


# --- validation ---------------------------------------------------------------


def strings(value, where, errs):
    if value is None:
        return []
    if not (isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)):
        errs.append(f"{where}: must be a list of nonempty strings")
        return []
    return list(value)


def argvs(value, where, errs):
    out = []
    if value is None:
        return out
    if not isinstance(value, list):
        errs.append(f"{where}: must be a list of argv lists")
        return out
    for i, argv in enumerate(value):
        if not (isinstance(argv, list) and argv and all(isinstance(t, str) and t for t in argv)):
            errs.append(f"{where}[{i}]: must be a nonempty list of nonempty strings")
        elif any(has_control(t, "\n\r\t") for t in argv):
            errs.append(f"{where}[{i}]: contains an unsupported control character")
        else:
            out.append(tuple(argv))
    return out


def hosts(values, where, errs):
    out = []
    for i, value in enumerate(strings(values, where, errs)):
        labels = value.lower().split(".")
        if (
            value.isascii()
            and len(value) <= 253
            and len(labels) >= 2
            and all(LABEL.fullmatch(label) for label in labels)
            and not labels[-1].isdigit()
        ):
            out.append(value.lower())
        else:
            errs.append(f"{where}[{i}]: not an exact valid host (no wildcards, schemes, ports, paths, IPs)")
    return out


def selectors(section, where, keys, errs):
    empty = {key: [] for key in keys}
    if section is None:
        return empty
    if not isinstance(section, dict):
        errs.append(f"{where}: must be a table")
        return empty
    if set(section) - set(keys):
        errs.append(f"{where}: unknown field(s)")
    return {
        key: argvs(section.get(key), f"{where}.{key}", errs)
        if key == "command_prefixes"
        else strings(section.get(key), f"{where}.{key}", errs)
        for key in keys
    }


def root_kind(root):
    """(kind, parts): kind is 'bad', 'broad' (/, ~/ or a drive root), 'ok' (absolute) or 'relative'."""
    if has_control(root):
        return "bad", []
    if root == ".":
        return "relative", []  # exactly the config file's directory; '.' inside a root stays refused
    if BROAD_ROOT.fullmatch(root):
        return "broad", []
    prefix = re.match(r"(~/|/|[A-Za-z]:[\\/])", root)
    if not prefix and (root.startswith(("~", "\\")) or (os.name != "nt" and "\\" in root)):
        return "bad", []  # ~user forms, rooted or separator-ambiguous relative forms
    parts = [p for p in re.split(r"[\\/]+", root[prefix.end() :] if prefix else root) if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return "bad", []
    return ("ok" if prefix else "relative"), parts


def parse(data, base):
    """Returns a validated settings namespace, or raises Failure. Relative roots are joined
    lexically to base (the config file's directory); nothing is resolved on disk."""
    errs = []
    mode = data.get("mode")
    if mode not in MODES:
        errs.append("mode: must be strict, normal or full")
    ack = data.get("acknowledge_code_exec", False)
    if not isinstance(ack, bool):
        errs.append("acknowledge_code_exec: must be true or false")
    if "workspaces" not in data:
        errs.append("workspaces: required")
    roots, root_info = [], []
    for i, root in enumerate(strings(data.get("workspaces"), "workspaces", errs)):
        kind, parts = root_kind(root)
        if kind == "bad":
            errs.append(f"workspaces[{i}]: unsafe root (control characters, '.', '..', ADS or ambiguous form)")
            continue
        effective = os.path.join(base, *parts) if kind == "relative" else root
        roots.append(effective)
        root_info.append((i, effective, kind))
    network = data.get("network")
    if network is not None and not isinstance(network, dict):
        errs.append("network: must be a table")
        network = {}
    domains = hosts((network or {}).get("allowed_domains"), "network.allowed_domains", errs)
    allow = selectors(data.get("always_allow"), "always_allow", SELECTORS, errs)
    deny = selectors(data.get("always_deny"), "always_deny", SELECTORS, errs)
    for section, name in ((allow, "always_allow"), (deny, "always_deny")):
        section["domains"] = hosts(section["domains"], f"{name}.domains", errs)
    cats = {}
    raw = data.get("dangerous_categories", {})  # an absent table, or category, means none
    if not isinstance(raw, dict):
        errs.append("dangerous_categories: must be a table")
        raw = {}
    for i, (cid, entry) in enumerate(raw.items()):
        builtin = cid in BUILTIN
        where = f"dangerous_categories.{cid}" if builtin else f"dangerous_categories[custom entry {i}]"
        if not CATEGORY_ID.fullmatch(cid):
            errs.append("dangerous_categories: invalid category ID")
        elif not (isinstance(entry, dict) and set(entry) <= {"description", "matchers"}):
            errs.append(f"{where}: must be a table with only description and matchers")
        else:
            cats[cid] = selectors(entry.get("matchers"), f"{where}.matchers", MATCHERS, errs)
            if not builtin and not any(cats[cid].values()):
                errs.append(f"{where}.matchers: a custom category needs at least one matcher")
    if errs:
        raise Failure(errs)
    learned = data.get("learned_rules", [])
    return SimpleNamespace(
        mode=mode, roots=list(dict.fromkeys(roots)), root_info=root_info, domains=domains,
        allow=allow, deny=deny, cats=cats, learned=learned, ack=ack,
        net_explicit=isinstance(network, dict) and "allowed_domains" in network,
        # Raw presence, even an empty list; used only by the full-autonomy network decision.
        allow_domains_explicit=isinstance(data.get("always_allow"), dict) and "domains" in data["always_allow"],
    )


# --- shared report helpers (also used by generate_claude_code) ------------------


def root_report(cfg, effect, applies=None):
    """(one leading warning line or none, basis lines) for broad and relative roots, by index.
    applies(root), when given, keeps only the broad roots the effect is true for."""
    broad = [f"workspaces[{i}] ({BROAD_NAMES.get(r, 'drive root')})" for i, r, kind in cfg.root_info
             if kind == "broad" and (applies is None or applies(r))]
    warning = [f"WARNING: broad workspace root: {', '.join(broad)}: {effect}"] if broad else []
    basis = [f"workspaces[{i}]: relative root resolved lexically against the config file's directory "
             "(symlinks are not resolved; the working directory is not used)"
             for i, _, kind in cfg.root_info if kind == "relative"]
    return warning, basis


def covering(argv, allows, usable=None):
    """Index of the first owner allow whose tokens are a prefix of argv (identity included), or None."""
    for j, a in enumerate(allows):
        if (usable is None or usable(a)) and tuple(argv[: len(a)]) == tuple(a):
            return j
    return None


def overlaps(allows, prompts, word, usable=None):
    """Report lines for owner allows narrower than a broader emitted prompt; both entries stay."""
    return [
        f"conflict: overlap: always_allow.command_prefixes[{j}] is narrower than the {label} {word}; "
        f"both are emitted and the broader {word} still applies to matching commands"
        for j, a in enumerate(allows) if usable is None or usable(a)
        for p, label in prompts.items() if len(p) < len(a) and tuple(a[: len(p)]) == tuple(p)
    ]


def code_exec_name(argv, stricter=()):
    """Recognized code-execution prefix that argv starts with or would cover, or None. The check runs on
    the intersection of argv and that prefix; a stricter emitted prefix covering the whole intersection
    removes the hit, while a narrower one does not."""
    name = re.split(r"[\\/]", argv[0])[-1].lower().removesuffix(".exe")
    tokens = ("python3" if CODE_EXEC_VERSIONED.fullmatch(name) else name, *argv[1:])
    for prefix in CODE_EXEC:
        n = min(len(prefix), len(tokens))
        if tuple(tokens[:n]) != prefix[:n]:
            continue
        both = (*argv, *prefix[len(argv):])
        if not any(tuple(both[: len(s)]) == tuple(s) for s in stricter):
            return name if len(prefix) == 1 else " ".join(prefix)
    return None


def code_exec_warning(cfg, items, note, stricter=()):
    """One consolidated report line for effective allows of code-execution prefixes; report only.
    stricter holds the emitted argv prefixes whose decision beats allow."""
    hits = [(i, name) for i, argv in items if (name := code_exec_name(argv, stricter))]
    if cfg.ack or not hits:
        return []
    listed = ", ".join(f"always_allow.command_prefixes[{i}] ({safe(name)})" for i, name in hits)
    return [
        f"WARNING: high risk: arbitrary code execution: {listed} allow an interpreter, shell or task runner "
        "that can run any code. Deletes, git push or external messages done indirectly by that code may not "
        f"hit a separate ask or prompt rule. {note} Top-level acknowledge_code_exec = true silences only this "
        "warning; rules are not changed."
    ]


def summary_line(translated, untranslated, hidden, omitted=None):
    """The default report's closing line in place of the advisory list; --verbose prints the list instead.
    omitted, when given, is the adapter's count of requested items that produced no output."""
    skipped = "" if omitted is None else (
        f"{omitted} requested item(s) not emitted (untranslatable, report-only or dropped by the mode; "
        "see the lines above); ")
    return (f"summary: {translated} emitted (in the generated config only; active runtime rules not verified); "
            f"{skipped}{untranslated} 'not translated:' diagnostic(s) (other omissions are shown in their own lines); "
            f"{hidden} advisory note(s) hidden (rerun with --verbose for the full list)")


def reports(lines, advisories, translated, untranslated, omitted=None):
    """(full report, default report): the same lines, ending in the advisory list or in one summary line."""
    full = lines + ["advisory: " + g for g in advisories]
    brief = lines + [summary_line(translated, untranslated, len(advisories), omitted)]
    return "\n".join(full) + "\n", "\n".join(brief) + "\n"


def read_config(path):
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise Failure(["config: not a regular file (symlinks are not followed)"])
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            raw = handle.read(MAX_CONFIG + 1)
    except OSError:
        raise Failure(["config: unreadable"]) from None
    if len(raw) > MAX_CONFIG:
        raise Failure(["config: too large"])
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Failure(["config: malformed TOML (or not UTF-8)"]) from None


# --- translation --------------------------------------------------------------


def learned_status(entry, now):
    """'invalid', 'expired' or 'active'; now >= expires is expired (aware instants)."""
    if not isinstance(entry, dict):
        return "invalid"
    argv = entry.get("argv")
    if not (isinstance(argv, list) and argv and all(isinstance(t, str) and t for t in argv)):
        return "invalid"
    if entry.get("match", "exact") not in ("exact", "prefix"):
        return "invalid"
    expires = entry.get("expires")
    if not isinstance(expires, dt.datetime) or expires.utcoffset() is None:
        return "invalid"
    return "expired" if now >= expires else "active"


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
AUTO_KEYS = ("auto_review", "guardian_subagent")
GLOB_CHARS = re.compile(r"[*?\[\]{}]")
OPT_OUT = ("autonomy: control-plane protection disabled by [autonomy] protect_control_plane = false; sandboxed "
           "commands can then modify agent-permission.toml, AGENTS.md, CLAUDE.md, Claude settings and Codex rules and config")


def autonomy_table(data):
    """protect_control_plane flag; rejects auto_review/guardian_subagent and malformed [autonomy] tables."""
    table = data.get("autonomy")
    errs = []
    for where, scope in (("", data), ("autonomy.", table if isinstance(table, dict) else {})):
        for key in AUTO_KEYS:
            if key in scope:
                errs.append(f"{where}{key}: automatic approval review is not supported; approvals stay with the user")
        reviewer = scope.get("approvals_reviewer")
        if isinstance(reviewer, str) and reviewer.strip().lower() in AUTO_KEYS:
            errs.append(f"{where}approvals_reviewer: automatic approval review is not supported")
    if table is not None and not isinstance(table, dict):
        errs.append("autonomy: must be a table")
    elif isinstance(table, dict):
        if set(table) - {"protect_control_plane", *AUTO_KEYS, "approvals_reviewer"}:
            errs.append("autonomy: unknown field(s)")
        if not isinstance(table.get("protect_control_plane", True), bool):
            errs.append("autonomy.protect_control_plane: must be true or false")
    if errs:
        raise Failure(errs)
    return table.get("protect_control_plane", True) if isinstance(table, dict) else True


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
        return head, report, [], False
    absolute, skipped = [], 0
    for p in dict.fromkeys(auto.paths):
        if os.path.isabs(p) and not GLOB_CHARS.search(p) and not has_control(p):
            absolute.append(p)
        else:
            skipped += 1
    tables = [f"[permissions.{PROFILE}.filesystem.\":workspace_roots\"]"]
    tables += [f'{literal(rel)} = "read"' for rel in CONTROL_PLANE]
    if absolute:
        tables += ["", f"[permissions.{PROFILE}.filesystem]"] + [f'{literal(p)} = "read"' for p in absolute]
    report.append(f"autonomy: control-plane protection adds {len(CONTROL_PLANE)} workspace-relative and "
                  f"{len(absolute)} absolute read-only filesystem entries (sandboxed commands only)")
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
    # Protected full without any network policy: enable the profile network and leave the proxy to existing layers.
    network_default_on = full_auto and autonomy.protect and not explicit_net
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

    # Explicit always_allow hosts join the baseline allowlist; deny wins for any host in both.
    allowed = list(dict.fromkeys([*cfg.domains, *cfg.allow["domains"]]))
    table = {h: "allow" for h in allowed}
    table.update({h: "deny" for h in dict.fromkeys(cfg.deny["domains"])})
    enabled = network_default_on or "allow" in table.values()
    snippet = [f'default_permissions = "{PROFILE}"', ""]
    if table:
        snippet += ["[features]", "network_proxy = true", ""]
    snippet += [f"[permissions.{PROFILE}]", 'extends = ":workspace"', ""]
    if cfg.roots:
        snippet += [f"[permissions.{PROFILE}.workspace_roots]"]
        snippet += [f"{json.dumps(r, ensure_ascii=False)} = true" for r in cfg.roots] + [""]
    snippet += [f"[permissions.{PROFILE}.network]", f"enabled = {str(enabled).lower()}", ""]
    if table:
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
    if full_auto and not unsandboxed:
        # Exactly one summary line for sandboxed full; the per-host lines below keep the detail.
        if network_default_on:
            auto_report.append(
                "network: network fields omitted: network.enabled = true, no proxy key or domain table; sandboxed "
                "commands get direct outbound network unless an existing config layer or managed policy enables "
                "the proxy (runtime unverified)")
        elif not enabled:
            auto_report.append(
                "network: offline: no effective allowed hosts (empty or absent allowlists, or every host denied); "
                "profile network.enabled = false for sandboxed commands")
        else:
            n = sum(1 for d in table.values() if d == "allow")
            auto_report.append(
                f"network: generated allowlist: {n} exact host(s) allowed through features.network_proxy for "
                "sandboxed commands; per-host and deny-wins details are listed separately")

    hosts_added = [] if not applied else [f"always_allow.domains[{i}]: also denied; deny wins" if table[h] == "deny" else
                   f"always_allow.domains[{i}]: exact host added to the profile network allowlist (sandboxed commands only)"
                   for i, h in enumerate(cfg.allow["domains"])]
    gaps = [f"network.allowed_domains[{i}]: also denied; deny wins" for i, h in enumerate(cfg.domains)
            if applied and table[h] == "deny"]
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
        report=full, brief=brief, warnings=warnings,
    )


def build(path, now=None, autonomy=False, destinations=()):
    """destinations: absolute files the installer will write; the standalone generator cannot know them."""
    now = now or dt.datetime.now(dt.timezone.utc)
    data = read_config(path)
    auto = None
    if autonomy:
        protect = autonomy_table(data)
        try:
            presets = PP.validate_presets(data.get("presets"))
        except ValueError as exc:
            raise Failure([str(exc)]) from None
        home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
        paths = [os.path.abspath(path), *destinations, os.path.join(home, "config.toml"), os.path.join(home, "rules")]
        auto = SimpleNamespace(presets=presets, protect=protect, paths=paths)
    else:
        autonomy_table(data)
    cfg = parse(data, os.path.dirname(os.path.abspath(path)))
    if auto:
        auto.outside = outside_acks(data, cfg)
    return translate(cfg, now, auto)


VERBOSE_HELP = "print the full coverage report with every advisory note (default: one summary line instead)"


def block(title, body):
    return f"----- BEGIN {title} -----\n{body}----- END {title} -----\n"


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
