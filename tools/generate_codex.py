#!/usr/bin/env python3
"""Translate agent-permission.toml into Codex rules, a profile snippet and a report.

Usage: python3 -B tools/generate_codex.py [--config agent-permission.toml]
(--config defaults to ./agent-permission.toml). Standard library only (Python 3.11 or newer). Prints three blocks to stdout
(rules text, TOML snippet for manual merge, coverage report) and writes
nothing. Diagnostics name fields and indexes, never raw input values. The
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
    "core per-effect always_allow precedence.",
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
    if has_control(root):
        return "bad"
    prefix = re.match(r"(~/|/|[A-Za-z]:[\\/])", root)
    if not prefix:
        return "relative"
    parts = [p for p in re.split(r"[\\/]+", root[prefix.end() :]) if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return "bad"
    return "ok"


def parse(data):
    """Returns a validated settings namespace, or raises Failure."""
    errs = []
    mode = data.get("mode")
    if mode not in MODES:
        errs.append("mode: must be strict, normal or full")
    if "workspaces" not in data:
        errs.append("workspaces: required")
    roots, relative = [], []
    for i, root in enumerate(strings(data.get("workspaces"), "workspaces", errs)):
        kind = root_kind(root)
        if kind == "ok":
            roots.append(root)
        elif kind == "relative":
            relative.append((i, root))
        else:
            errs.append(f"workspaces[{i}]: unsafe root (control characters, '..', ADS or too broad)")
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
    raw = data.get("dangerous_categories")
    if not isinstance(raw, dict):
        errs.append("dangerous_categories: must be a table")
        raw = {}
    for cid in BUILTIN:
        if cid not in raw:
            errs.append(f"dangerous_categories: missing built-in category {cid}")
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
        mode=mode, roots=list(dict.fromkeys(roots)), relative=relative, domains=domains,
        allow=allow, deny=deny, cats=cats, learned=learned,
    )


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


def translate(cfg, now):
    want, conflicts = {}, set()

    def add(argv, decision, source):
        old = want.get(argv)
        if old and old[0] != decision:
            conflicts.add(f"{safe(list(argv))}: {old[0]} ({old[1]}) vs {decision} ({source}); strictest kept")
        if old is None or RANK[decision] > RANK[old[0]]:
            want[argv] = (decision, source)

    for argv in cfg.deny["command_prefixes"]:
        add(argv, "forbidden", "always_deny")
    for argv in cfg.allow["command_prefixes"]:
        add(argv, "allow", "always_allow")
    if cfg.mode != "full":
        for cid, prefixes in BUILTIN_PREFIXES.items():
            for argv in prefixes:
                add(argv, "prompt", f"built-in {cid}")
        for cid, matchers in cfg.cats.items():
            for argv in matchers["command_prefixes"]:
                add(argv, "prompt", f"category {cid}")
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

    allowed = list(dict.fromkeys(cfg.domains))
    extra = [h for h in dict.fromkeys(cfg.allow["domains"]) if h not in allowed]
    table = {h: "allow" for h in allowed}
    table.update({h: "deny" for h in dict.fromkeys(cfg.deny["domains"])})
    enabled = "allow" in table.values()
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

    gaps = [f"workspaces[{i}] = {safe(r)}: relative root, no safe transport; omitted; not enforced" for i, r in cfg.relative]
    gaps += [f"always_allow.domains[{i}]: not in network.allowed_domains; not added (would widen); not enforced"
             for i, h in enumerate(cfg.allow["domains"]) if h in extra]
    gaps += [f"network.allowed_domains[{i}]: also denied; deny wins" for i, h in enumerate(cfg.domains) if table[h] == "deny"]
    for name, section in (("always_allow", cfg.allow), ("always_deny", cfg.deny)):
        for key in ("paths", "tools", "categories"):
            gaps += [f"{name}.{key}[{i}] = {safe(v)}: {GAP_REASONS[key]}" for i, v in enumerate(section[key])]
    for cid, matchers in cfg.cats.items():
        for key in ("paths", "domains", "tools"):
            gaps += [f"dangerous_categories.{cid}.matchers.{key}[{i}] = {safe(v)}: {GAP_REASONS[key]}"
                     for i, v in enumerate(matchers[key])]
    categories = []
    for cid, matchers in cfg.cats.items():
        n = len(BUILTIN_PREFIXES.get(cid, ())) + len(matchers["command_prefixes"])
        if cfg.mode == "full":
            state = "no mode gate in full: no rules emitted; not enforced"
        elif n:
            state = f"{n} command prefix rule(s) -> prompt; other effects advisory"
        else:
            state = "no command prefix: advisory only, not enforced"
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
    report += [f"WARNING: {w}" for w in warnings]
    report += ["conflict: " + c for c in sorted(conflicts)]
    report += ["category " + c for c in categories]
    report += ["not translated: " + g for g in gaps]
    report += notes
    report += ["advisory: " + g for g in FIXED_GAPS]
    return SimpleNamespace(
        rules="\n".join(rules) + "\n", snippet="\n".join(snippet) + "\n",
        report="\n".join(report) + "\n", warnings=warnings,
    )


def build(path, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    return translate(parse(read_config(path)), now)


def block(title, body):
    return f"----- BEGIN {title} -----\n{body}----- END {title} -----\n"


def render(result):
    return "\n".join(
        (block("RULES", result.rules), block("TOML SNIPPET", result.snippet), block("COVERAGE REPORT", result.report))
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print Codex rules, profile snippet and coverage report.")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    args = parser.parse_args(argv)
    try:
        result = build(args.config)
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    if getattr(sys.stdout, "reconfigure", None):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(render(result))
    for warning in result.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
