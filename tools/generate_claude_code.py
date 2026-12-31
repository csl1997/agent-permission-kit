#!/usr/bin/env python3
"""Translate agent-permission.toml into a Claude Code permissions fragment and a report.

Usage: python3 -B tools/generate_claude_code.py [--config agent-permission.toml] [--verbose]
(--config defaults to ./agent-permission.toml). Standard library only (Python 3.11
or newer). Prints two blocks to stdout (a JSON settings fragment holding the
allow, ask and deny arrays for manual merge, and a coverage report ending in one
summary line, or in the advisory notes with --verbose) and writes nothing. The config path must be a safe regular .toml file outside any .claude
location; user settings and account files are never read. Diagnostics name
fields and indexes, never raw input values. Selectors that cannot be expressed
safely are reported by structural index and omitted, never widened.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_claude_code.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import datetime as dt
import difflib
import json
import os
import posixpath
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import permission_presets as PP  # noqa: E402

# Adapter-neutral helpers. GC and IC remain module-visible aliases of the same module for compatibility.
GC = IC = C
Failure = C.Failure
block = C.block
SETTINGS_NAME = "agent-permission-kit.settings.json"
LISTS = ("allow", "ask", "deny")
RANK = {"allow": 0, "ask": 1, "deny": 2}
BUILTIN_TOOLS = ("Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "Skill", "TodoWrite", "WebFetch",
                 "WebSearch", "Write")
# Letters, digits and _ . / = : @ + -: no whitespace, quotes, shell punctuation, globs or parentheses.
BASH_WORD_RE = re.compile(r"[\w./=:@+-]+")
# Rule delimiters, escapes, glob classes and braces, ? and ADS-style colons; "*" is handled per use.
RESERVED = frozenset('\\()[]{}?:"')
TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*", re.ASCII)
TOOL_PART = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?", re.ASCII)
WINDOWS = re.compile(r"[A-Za-z]:")
# A drive-letter absolute path: Claude Code matches Windows paths in POSIX form (C:\x -> /c/x, written //c/x).
DRIVE = re.compile(r"([A-Za-z]):[\\/]")
# The documented literal form of the same anchor: //c or //c/... (a single-letter first component).
LITERAL_DRIVE = re.compile(r"//([A-Za-z])(?:/|$)")
_MCP_PART = r"[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?"
# Deny and ask rules accept a glob in the tool-name position (official docs): "mcp__*", "*_suffix", ...
# Allow rules accept one only after a literal mcp__<server>__ prefix, so this never applies to allow.
TOOL_GLOB = re.compile(r"[A-Za-z0-9_*-]*\*[A-Za-z0-9_*-]*")
MCP_EXACT = re.compile(rf"mcp__{_MCP_PART}__{_MCP_PART}")
MCP_WILDCARD = re.compile(r"mcp__([A-Za-z0-9_-]+)__([A-Za-z0-9_-]*)\*")
# Settings and account names that no config or target path may contain.
PROTECTED = frozenset({".claude.json", "settings.json", "settings.local.json", ".credentials.json"})
LEARNED_KEYS = {"argv", "match", "expires"}

LEARNED_TEXT = {
    "invalid": "ignored: invalid or missing field, or unknown key; not emitted",
    "expired": "expired (now >= expires): treated as absent; not emitted",
    "active": "valid but report-only: standing allow rules are permanent, not suited to learned expiry; never emitted",
}
SCOPE_LEAD = "scope: workspaces only anchor root-relative path selectors and are not enforced as a boundary; "
SCOPE_MID = "Relative roots are resolved lexically against the config file's directory. "
SANDBOX_HEAD = (
    "sandbox: permission rules and Claude Code's sandbox are separate layers. The sandbox, if you enable it, "
    "applies to shell commands such as Bash and their subprocesses, not to built-in file or web tools, MCP or "
    "hooks. Permission rules govern tool calls, and Read and Edit deny rules also apply to recognizable Bash "
    "file commands, but rules are not an OS boundary on their own. With the sandbox enabled, paths and domains from loaded permission rules are "
    "merged into its configuration: WebFetch(domain:...) allow and deny rules feed its network domain list, "
    "Read and Edit deny rules feed its file restrictions, and Edit allow rules contribute writable paths; "
    "whether a given rule is merged can depend on its settings source and managed policy. A bare WebFetch "
    "entry names no domain. "
)
COMPAT_LEAD = "compatibility is provisional: no Claude Code CLI run has accepted this fragment here; "
FIXED_GAPS = (
    "native precedence (documented by Claude Code, not verified here): deny is evaluated first, then ask, "
    "then allow, and the first match decides. Overlapping patterns are kept as independent entries, never "
    "merged, narrowed or widened, so a broad deny or ask overrides a narrower allow. Only exactly "
    "identical entries are collapsed, strongest first (deny > ask > allow). A built-in default ask prefix "
    "that a translatable owner always_allow prefix fully covers (same or shorter token prefix) is not emitted; "
    "explicit deny and explicit category matchers are never skipped, and a narrower allow cannot remove a "
    "broader ask.",
    "mode semantics: strict and normal only add native ask entries, and built-in default prefixes only for "
    "categories present in the config; strict's two confirmations and normal's single approval are not "
    "enforced. full adds no ask entries and does not change native defaults.",
    "semantic categories: external_message and payment have no command or tool meaning; only explicit "
    "matchers added to them are translated (partial), and uncertainty asks are not enforced.",
    "double confirmation, approval context, approval_timeout_seconds and notify.on_timeout: not enforced.",
    "temp classification: temp_file_patterns and disposable scratch checks are not translated; delete prefixes "
    "ask even for temp files, and other deletion routes (editors, scripts, mv, find -delete) are not covered.",
    "expiry and learning: learned rules are never emitted and learning settings are not enforced. Emitted "
    "rules in the allow array have no automatic expiry, so they are not suitable for learned expiry; ask and "
    "deny are not allow. A universal expiry (TTL) for an interactive human approval prompt is unverified; "
    "no timeout behavior is assumed.",
    SCOPE_LEAD + "they never become additionalDirectories and grant nothing by themselves. " + SCOPE_MID
    + "network.allowed_domains is report-only and not enforced; no sandbox keys are generated.",
    SANDBOX_HEAD + "Optional sandbox setup is manual: see the official sandboxing (permission rules) "
    "and settings docs.",
    "dontAsk: in Claude Code's dontAsk permission mode, calls that would prompt are denied. This is a "
    "denial, not an approval and not a timeout, so ask entries act as denials there; whether an ask entry "
    "prompts at all depends on the permission mode.",
    "path entries are Read and Edit entries only, never Write(path); the version-dependent forms Read(*) "
    "and Edit(*) are never emitted. Paths are not resolved on disk (no symlink or existence check). Spaces "
    "and Unicode letters inside a component are kept as written; components with edge whitespace, control or "
    "format characters, or the reserved characters \\ ( ) [ ] { } ? : \" are omitted. Wildcard-only "
    "selectors are anchored to each workspace root (or kept when explicitly ~/ or / anchored); in "
    "always_allow they carry a whole-tree warning.",
    "MCP: exact mcp__server__tool names (the server part may contain __), and the explicit wildcard forms "
    "mcp__server__* and mcp__server__prefix* (literal server, one trailing *) are emitted, never "
    "parenthesized MCP rules; per the official permissions docs, parenthesized MCP rules are skipped in "
    "settings. A bare mcp__server name is not widened to the whole server (the config contract is an exact "
    "tool name); write mcp__server__* to cover every tool of that server on purpose. Deny and ask rules "
    "also accept a glob anywhere in the tool name (for example mcp__*), as the official docs describe; "
    "allow globs are accepted only in the forms above.",
    "Bash entries are argument patterns ending in ' *'; wrappers, aliases, options placed before a "
    "subcommand and compound or generated commands are not guaranteed to match. Tokens with whitespace, "
    "quotes, shell punctuation, globs or parentheses are omitted and reported, never widened.",
    "other tool integrations are covered only by exact tool names in always_allow, always_deny and matchers. "
    "A syntactically valid name outside the documented built-in list is emitted exactly as written, with "
    "one grouped spelling reminder; a misspelled name matches nothing.",
    COMPAT_LEAD + "runtime precedence and acceptance are pending.",
)
PROTECTED_FILES = ("agent-permission.toml", "AGENTS.md", "CLAUDE.md", ".claude/settings*.json", ".codex/rules/*",
                   SETTINGS_NAME, f".claude/{SETTINGS_NAME}")
# Anchored literal sandbox denyWrite names per base directory (settings files are handled per platform).
SANDBOX_LITERALS = ("agent-permission.toml", "AGENTS.md", "CLAUDE.md", SETTINGS_NAME, f".claude/{SETTINGS_NAME}",
                    ".codex/rules")
RULE_FILE = ".claude/rules/agent-permission.md"
# Protected per base instead of AGENTS.md and CLAUDE.md under [autonomy] protect_instruction_files = false.
INSTRUCTION_SWAP = (RULE_FILE, ".codex/config.toml")


def without_instructions(names):
    return (*(n for n in names if n not in ("AGENTS.md", "CLAUDE.md")), *INSTRUCTION_SWAP)


# Sandbox path wildcards on macOS (official settings reference); no literal encoding is documented for them.
# A paired [...] is a character class there as well (see sandbox_glob); braces stay literal. The one documented
# exception: a whole component such as [user-id], whose hyphen range is descending, is literal in sandbox lists.
SANDBOX_GLOB = frozenset("*?")
SANDBOX_CLASS = re.compile(r"\[[^\]]*\]")
SANDBOX_LITERAL_CLASS = re.compile(r"\[([a-z]+)-([a-z]+)\]", re.ASCII)
AUTONOMY_MODE = {"strict": None, "normal": "acceptEdits", "full": "bypassPermissions"}
AUTO_REFUSAL = ("defaultMode auto is not generated: auto mode needs a classifier-backed decision, and this kit "
                "keeps a human in the approval loop; choose normal or full through the mode field instead")
AUTONOMY_SANDBOX_TAIL = (
    "Under --autonomy the sandbox keys in the fragment are generated for manual merge; their runtime behavior "
    "is pending verification. Write protection is partial: it does not cover shell commands when the sandbox "
    "is unavailable or when commands are excluded from it, and non-file tools such as MCP tools and hooks are "
    "not checked by Edit rules or denyWrite. Windows sandbox path syntax is not verified, so drive-anchored "
    "roots are never written to sandbox paths. See the official sandboxing docs."
)
AUTONOMY_MODE_TEXT = {
    "normal": (
        "mode semantics (--autonomy normal): adds the ask entries, defaultMode acceptEdits and sandbox keys, and "
        "keeps always_allow and presets. Strict's two confirmations and normal's single approval are not "
        "enforced; ask entries only prompt in modes that prompt."
    ),
    "full": (
        "mode semantics (--autonomy full): adds no allow or ask entries (always_allow, presets and category asks "
        "are dropped), preserves deny, and sets defaultMode bypassPermissions. Nothing prompts in that mode "
        "except what the deny entries and sandbox block."
    ),
}
AUTONOMY_WORKSPACES = {
    "normal": "under --autonomy normal they are also written to permissions.additionalDirectories and "
              "sandbox.filesystem.allowWrite (drive-anchored roots and roots containing a sandbox wildcard only to "
              "the former), which grants access "
              "beneath them. ",
    "full": "under --autonomy full they are not written to additionalDirectories or sandbox paths. ",
}
AUTONOMY_NETWORK = {
    "normal": "Only allowlist pre-approves hosts in sandbox.network.allowedDomains; runtime pending.",
    "full": "network.allowed_domains is report-only and not enforced; no network rule is generated.",
}


def fixed_gaps(mode, autonomy):
    """Advisory lines; strict (with or without --autonomy) and plain output keep the base text."""
    if not autonomy or mode not in AUTONOMY_MODE_TEXT:
        return FIXED_GAPS
    swaps = {
        "mode semantics:": AUTONOMY_MODE_TEXT[mode],
        "scope:": SCOPE_LEAD + AUTONOMY_WORKSPACES[mode] + SCOPE_MID + AUTONOMY_NETWORK[mode],
        "sandbox:": SANDBOX_HEAD + AUTONOMY_SANDBOX_TAIL,
        "compatibility is provisional:": COMPAT_LEAD + "runtime precedence and acceptance are pending, "
        "including defaultMode, sandbox and denyWrite behavior under --autonomy.",
    }
    return tuple(next((text for prefix, text in swaps.items() if gap.startswith(prefix)), gap)
                 for gap in FIXED_GAPS)


CODE_EXEC_NOTE = (
    "Claude Code still applies a matching deny or ask entry (deny, then ask, then allow), but the commands and "
    "file changes that program makes are not checked against these rules."
)
ROOT_EFFECT = (
    "root-relative path selectors are anchored to it, so they match across the whole tree beneath it; it is "
    "not added as additionalDirectories and generates no allow entry by itself; review before merging."
)


# --- safe config reading --------------------------------------------------------


def read_source(path):
    return C.load_toml(read_source_bytes(path))


def read_source_bytes(path):
    """Bytes of a safe regular .toml file; symlinks, links and special files are refused."""
    full = C.clean_path(path)
    parts = [p.lower() for p in Path(full).parts]
    if not full.lower().endswith(".toml") or ".claude" in parts or PROTECTED & set(parts):
        raise Failure(["config: must be a .toml file outside any .claude or settings location"])
    try:
        if C.check_chain(os.path.dirname(full)) is not None:
            raise Failure(["config: unreadable"])
        raw, _ = C.inspect(full, limit=C.MAX_CONFIG, what="config")
    except OSError:
        raise Failure(["config: unreadable"]) from None
    if raw is None:
        raise Failure(["config: unreadable"])
    return raw


# --- selector translation -------------------------------------------------------


def anchor(root):
    """Claude path prefix for a configured root, or None when it cannot be written safely."""
    if root in ("/", "~/"):
        return root[:-1] or "/"  # joined with "/" below: "//x" (filesystem root) and "~/x" (home)
    drive = DRIVE.match(root) or LITERAL_DRIVE.match(root)
    if drive:
        parts = [p for p in re.split(r"[\\/]+", root[drive.end():]) if p]
        if not all(p not in (".", "..") and "*" not in p and plain_part(p) for p in parts):
            return None
        return "/".join((f"//{drive.group(1).lower()}", *parts))
    if WINDOWS.match(root) or "\\" in root:
        return None
    if root.startswith("~/"):
        head, rest = "~/", root[2:]
    elif root.startswith("/") and not root.startswith("//"):
        head, rest = "//", root[1:]
    else:
        return None
    parts = rest.removesuffix("/").split("/")
    if not all(p not in (".", "..") and "*" not in p and plain_part(p) for p in parts):
        return None
    return head + "/".join(parts)


def plain_part(part):
    """True for a nonempty component without edge whitespace, reserved, control or format characters."""
    return bool(part) and part == part.strip() and not any(
        c in RESERVED or unicodedata.category(c) in ("Zl", "Zp") or unicodedata.category(c).startswith("C")
        for c in part)


def whole_tree(value):
    """True when every component after an explicit ~/ or / anchor is a bare wildcard."""
    drive = DRIVE.match(value) or LITERAL_DRIVE.match(value)
    rest = value[drive.end():] if drive else value[2:] if value.startswith("~/") else value.lstrip("/")
    return all(p in ("*", "**") for p in re.split(r"[\\/]+" if drive else "/", rest))


def path_patterns(value, anchors):
    """(patterns, reason): explicit ~/ kept, OS-absolute /x -> //x, root-relative anchored per root."""
    if value.startswith("!"):
        return [], "gitignore negation is not supported"
    drive = DRIVE.match(value) or LITERAL_DRIVE.match(value)
    if not drive and (WINDOWS.match(value) or "\\" in value):
        return [], "Windows path is not supported"
    head = None
    if drive:
        head, rest = f"//{drive.group(1).lower()}/", re.sub(r"[\\/]+", "/", value[drive.end():])
    elif value.startswith("~/"):
        head, rest = "~/", value[2:]
    elif value.startswith("~") or value.startswith("//"):
        return [], "ambiguous anchor"
    elif value.startswith("/"):
        head, rest = "//", value[1:]
    else:
        rest = value
    parts = rest.split("/")
    if any(p in (".", "..") for p in parts):
        return [], "traversal or current-directory component"
    if not all(p == "**" or ("**" not in p and plain_part(p)) for p in parts):
        return [], ("empty component, edge whitespace, control or format character, reserved character "
                    "(\\ ( ) [ ] { } ? : \") or ** inside a component")
    if head:
        return [head + rest], None
    if not anchors:
        return [], "no supported workspace root to anchor to"
    return [f"{a}/{rest}" for a in anchors], None


def mcp_tool(name):
    """Exact mcp__<server>__<tool> name; the server part may itself contain __ (official docs)."""
    return bool(MCP_EXACT.fullmatch(name))


def mcp_wildcard(name):
    """'server' for mcp__<server>__*, 'tools' for mcp__<server>__<prefix>*, else None. The server
    segment is literal and glob-free, as Claude Code requires; a lone * elsewhere is never accepted."""
    found = MCP_WILDCARD.fullmatch(name)
    if not found:
        return None
    return "tools" if found.group(2) else "server"


def bash_ok(argv):
    return all(BASH_WORD_RE.fullmatch(token) for token in argv)


def bash_entry(argv):
    return f"Bash({' '.join(argv)} *)"


def entries_for(key, value, anchors, decision="allow"):
    """(native entries, reason); the entries are empty exactly when a reason is given."""
    if key == "command_prefixes":
        if bash_ok(value):
            return [bash_entry(value)], None
        return [], "Bash token outside the narrow safe ASCII set"
    if key == "paths":
        patterns, reason = path_patterns(value, anchors)
        return [f"{tool}({p})" for p in patterns for tool in ("Read", "Edit")], reason
    if key == "domains":
        host = C.hosts([value], "domain", [])
        return ([f"WebFetch(domain:{host[0]})"], None) if host else ([], "not an exact valid DNS domain")
    if key == "tools":
        if decision in ("deny", "ask") and TOOL_GLOB.fullmatch(value):
            return [value], None
        if value.lower().startswith("mcp__"):
            if mcp_tool(value) or mcp_wildcard(value):
                return [value], None
            if value.startswith("mcp__") and "__" not in value[5:] and TOOL_PART.fullmatch(value[5:]):
                return [], ("bare server-level MCP name: the config contract is an exact mcp__server__tool name, so "
                            "it is not widened to the whole server (Claude Code itself supports whole-server rules); "
                            "write mcp__server__* to say that explicitly")
            return [], "not a canonical mcp__server__tool name (parenthesized, wildcard or malformed MCP names are never emitted)"
        if TOOL_NAME.fullmatch(value):
            return [value], None
        return [], "not a valid exact tool name (ASCII letters, digits, _ or -; no parentheses, wildcards or spaces)"
    return [], "semantic category: no native matcher"


def spelling_hint(name):
    """Documented built-in tool name that a custom name probably meant, or None."""
    lowered = {t.lower(): t for t in BUILTIN_TOOLS}
    if name.lower() in lowered:
        return lowered[name.lower()]
    close = difflib.get_close_matches(name, BUILTIN_TOOLS, n=1, cutoff=0.75)
    return close[0] if close else None


def learned_state(entry, now):
    if isinstance(entry, dict) and set(entry) - LEARNED_KEYS:
        return "invalid"
    return C.learned_status(entry, now)


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


# --- translation ----------------------------------------------------------------


def join_path(base, name):
    return base.rstrip("/\\") + "/" + name


def sandbox_glob(path):
    """True if a sandbox path would act as a macOS wildcard: *, ?, or a paired [...] class. No literal form is
    documented for these, so such a path is omitted rather than escaped; braces are literal and do not count.
    The documented exception is a whole lowercase component like [user-id] whose range is descending (the letter
    left of the hyphen sorts after the one right of it): it is literal. It is exempt only when no other bracket
    remains in the path."""
    parts = path.split("/")
    kept = [p for p in parts if not ((m := SANDBOX_LITERAL_CLASS.fullmatch(p)) and m[1][-1] > m[2][0])]
    if len(kept) < len(parts) and set("[]") & set("".join(kept)):
        return True
    return bool(SANDBOX_GLOB & set(path)) or SANDBOX_CLASS.search("/".join(kept)) is not None


def autonomy_roots(cfg, gaps):
    """(directories, sandbox paths) from the safely parsed roots. Directory lists are not Edit rule anchors, so
    every valid root is kept, including / and ~/ (broad roots are warned about by the baseline root reporter);
    drive-anchored roots stay out of the sandbox because Windows sandbox path syntax is not verified."""
    roots, writable, globbed = [], [], set()
    for i, root, kind in cfg.root_info:
        drive = bool(DRIVE.match(root) or LITERAL_DRIVE.match(root))
        roots.append(root if drive or root in ("/", "~/") else posixpath.normpath(root))
        if drive:
            gaps.append(f"workspaces[{i}]: Windows sandbox path syntax is not verified; kept in additionalDirectories "
                        "only, not in sandbox filesystem.allowWrite")
        elif sandbox_glob(roots[-1]):
            # A sandbox wildcard would widen the writable path; it is omitted there, never escaped or widened.
            if roots[-1] not in globbed:
                globbed.add(roots[-1])
                gaps.append(f"workspaces[{i}]: contains a sandbox wildcard (*, ?, ** or [...]) with no documented "
                            "literal form; omitted from sandbox filesystem.allowWrite only, kept in additionalDirectories")
        else:
            writable.append(roots[-1])
    return list(dict.fromkeys(roots)), list(dict.fromkeys(writable))


def translate(cfg, now, presets=(), autonomy=False, context=None):
    context = context or SimpleNamespace(config=None, cwd=None, protect=True)
    # Protection and its opt-out exist only where autonomy changes behavior: normal and full.
    active = autonomy and cfg.mode in ("normal", "full")
    protect = active and context.protect
    instructions = getattr(context, "instructions", True)
    extra, sandbox, warn_out, auto_report = {}, {}, [], []
    wanted, gaps, catn, skipped, covered, prompts, custom, trees, servers = {}, [], {}, {}, [], {}, [], [], []
    # Explicitly requested items that produce no entry or key; built-in protections and conflicts are not counted.
    unemitted = []
    used_roots = set()
    drop_allow = autonomy and cfg.mode == "full"
    denied_hosts = set(cfg.deny["domains"])
    allows = cfg.allow["command_prefixes"]
    labels = {cid: cid if cid in C.BUILTIN else f"custom entry {i}" for i, cid in enumerate(cfg.cats)}

    def where(cid):
        return f"dangerous_categories.{cid}" if cid in C.BUILTIN else f"dangerous_categories[{labels[cid]}]"

    # Effective roots (relative ones already resolved by C.parse), reported by original index.
    anchors, seen = [], set()
    for i, root, kind in cfg.root_info:
        if root in seen:
            continue
        seen.add(root)
        prefix = anchor(root)
        if prefix:
            anchors.append(prefix)
        else:
            label = " (drive root)" if kind == "broad" else ""
            gaps.append(f"workspaces[{i}]: root form cannot be anchored{label}; root-relative selectors skip it; "
                        "not enforced")
    anchors = list(dict.fromkeys(anchors))

    def emit(name, key, i, value, decision, source):
        entries, reason = entries_for(key, value, anchors, decision)
        if entries and key == "paths" and not value.startswith(("~", "/")) and not DRIVE.match(value):
            # A root-relative selector is anchored to every anchorable root.
            used_roots.update(r for _, r, _ in cfg.root_info if anchor(r))
        if reason:
            gaps.append(f"{name}.{key}[{i}]: {reason}; omitted; not enforced")
            if not entries:
                unemitted.append(f"{name}.{key}[{i}]")
        elif key == "tools" and "*" in value:
            if decision == "allow":
                servers.append(((name, key, i), entries))
        elif key == "tools" and value not in BUILTIN_TOOLS and not mcp_tool(value):
            hint = spelling_hint(value)
            custom.append(f"{name}.{key}[{i}]" + (f" (did you mean {hint}?)" if hint else ""))
        elif key == "paths" and name == "always_allow" and whole_tree(value):
            trees.append(((name, key, i), entries))
        for entry in entries:
            wanted.setdefault(entry, {})[source] = decision
        return entries

    for name, decision, selectors in (("always_deny", "deny", cfg.deny), ("always_allow", "allow", cfg.allow)):
        for key in C.SELECTORS:
            for i, value in enumerate(selectors[key]):
                # Full autonomy drops every allow decision below; a translatable allow selector is then not emitted.
                if emit(name, key, i, value, decision, name) and drop_allow and decision == "allow":
                    unemitted.append(f"{name}.{key}[{i}]")
    # Presets are plain Bash allow requests: they dedup and lose to an identical deny or ask, and they are
    # not owner allows, so they never cover (suppress) a built-in category ask.
    for argv in PP.preset_argvs(presets):
        wanted.setdefault(bash_entry(argv), {})["presets"] = "allow"
    if drop_allow:
        # One requested item per configured preset name, however many Bash entries it would expand to.
        unemitted += [f"presets.{p}" for p in presets]
    if cfg.mode == "full":
        # No category asks in full: every explicit matcher is reported by its category line and not emitted.
        unemitted += [f"{where(cid)}.matchers.{key}[{i}]" for cid, matchers in cfg.cats.items()
                      for key in C.MATCHERS for i in range(len(matchers[key]))]
    else:
        # Built-in defaults only for configured categories; a translatable owner allow that covers one wins.
        for cid, matchers in cfg.cats.items():
            for argv in C.BUILTIN_PREFIXES.get(cid, ()):
                shown = f"built-in {cid} prefix {C.safe(' '.join(argv))}"
                j = C.covering(argv, allows, bash_ok)
                if j is None:
                    wanted.setdefault(bash_entry(argv), {})[f"category {cid}"] = "ask"
                    prompts.setdefault(argv, shown)
                    catn.setdefault(cid, {})[bash_entry(argv)] = None
                else:
                    covered.append(f"conflict: {shown} is covered by always_allow.command_prefixes[{j}]; ask not "
                                   "emitted (owner allow wins; an explicit deny is never skipped)")
                    skipped[cid] = skipped.get(cid, 0) + 1
            for key in C.MATCHERS:
                for i, value in enumerate(matchers[key]):
                    entries = emit(f"{where(cid)}.matchers", key, i, value, "ask", f"category {labels[cid]}")
                    catn.setdefault(cid, {}).update(dict.fromkeys(entries))
                    if key == "command_prefixes" and entries:
                        prompts.setdefault(value, f"{where(cid)}.matchers.command_prefixes[{i}]")

    # A recorded whole-tool Bash ask (exact "Bash"; the matcher never emits Bash(*)) that no deny overrides.
    # Scoped Bash(<prefix> *) asks are not whole-tool asks and keep the sandbox auto-allow.
    bash_ask = (any("Bash" in m.get("tools", ()) for m in cfg.cats.values())
                and max(wanted.get("Bash", {}).values(), key=RANK.get, default="ask") != "deny")
    if autonomy:
        auto_report.append(f"autonomy: enabled for mode {cfg.mode}; runtime behavior of the generated keys is "
                           "pending verification")
        mode_key = AUTONOMY_MODE[cfg.mode]
        if mode_key:
            extra["defaultMode"] = mode_key
        if cfg.mode == "normal":
            roots, writable = autonomy_roots(cfg, gaps)
            if roots:
                extra["additionalDirectories"] = roots
                used_roots.update(r for _, r, _ in cfg.root_info)
            sandbox = {"enabled": True, "autoAllowBashIfSandboxed": not bash_ask}
            if bash_ask:
                auto_report.append("autonomy: a recorded whole-tool Bash ask is effective, so "
                                   "sandbox.autoAllowBashIfSandboxed is false: sandboxed commands are not auto-allowed "
                                   "and Bash keeps the ask entry; scoped Bash asks are unchanged; runtime pending")
            if writable:
                sandbox["filesystem"] = {"allowWrite": writable}
            if cfg.network_mode == "allowlist":
                sandbox["network"] = {"allowedDomains": [h for h in cfg.allowlist if h not in denied_hosts]}
        elif cfg.mode == "strict":
            auto_report.append("autonomy: strict adds no settings keys beyond the permission arrays")
        else:
            auto_report.append("autonomy: full emits no allow or ask entries (including presets and always_allow); "
                               "deny entries are preserved")
        if protect:
            bases = list(dict.fromkeys([*(r for _, r, _ in cfg.root_info),
                                        *([context.cwd] if context.cwd else [])]))
            denied = set()
            for base in bases:
                for name in PROTECTED_FILES if instructions else without_instructions(PROTECTED_FILES):
                    patterns, reason = path_patterns(join_path(base, name), [])
                    if patterns and any(base == r for _, r, _ in cfg.root_info):
                        used_roots.add(base)
                    if reason:
                        gaps.append(f"control-plane protection for workspace root {name}: {reason}; omitted")
                    denied.update(f"Edit({p})" for p in patterns)
            if context.config:
                patterns, reason = path_patterns(context.config, [])
                if reason:
                    gaps.append(f"control-plane protection for the input config path: {reason}; omitted")
                denied.update(f"Edit({p})" for p in patterns)
            destination = getattr(context, "destination", None)
            if destination:
                # The exact installed file; a * would turn the anchored entry into a wildcard, so it is never emitted.
                patterns, reason = ([], "wildcard character") if "*" in destination else path_patterns(destination, [])
                if reason:
                    gaps.append(f"control-plane protection for the installer destination: Edit deny omitted ({reason}); "
                                "not covered by Edit rules")
                denied.update(f"Edit({p})" for p in patterns)
            for entry in denied:
                wanted.setdefault(entry, {})["control plane"] = "deny"
            auto_report.append(f"autonomy: control-plane protection adds {len(denied)} Edit deny entries (config, "
                               + ("AGENTS.md, CLAUDE.md" if instructions else ", ".join(INSTRUCTION_SWAP))
                               + ", .claude/settings*.json, .codex/rules/*, and the generated "
                               f"file at ./{SETTINGS_NAME} and .claude/{SETTINGS_NAME}"
                               + ("; plus the exact installer destination where representable)" if destination else
                                  "; the standalone generator cannot know an installer --target-dir destination, so "
                                  "one elsewhere is covered only when the installer generates the file)"))
            if not instructions:
                auto_report.append("autonomy: [autonomy] protect_instruction_files = false: the generated control-plane "
                                   "rules no longer write-protect AGENTS.md or CLAUDE.md, so a user request for ordinary "
                                   "notes can edit them; changing a permission rule block left there still needs the "
                                   "owner's live, direct approval of the full diff (hard rule 1); a settings file you "
                                   "already merged keeps any deny entries it has, so remove the ones this kit "
                                   f"generated yourself if you want them editable; manually move that block into {RULE_FILE}")
            auto_report.append("autonomy: write protection is partial: Edit deny entries cover the built-in file "
                               "tools and recognizable Bash file commands only; the sandbox denyWrite does not apply "
                               "when the sandbox is unavailable or a command is excluded from it, and MCP tools and "
                               "hooks are not checked by either")
            if True:
                literals = {join_path(b.replace("\\", "/"), n) for b in bases
                            for n in (SANDBOX_LITERALS if instructions else without_instructions(SANDBOX_LITERALS))}
                if context.config:
                    literals.add(context.config)
                if destination:
                    if sandbox_glob(destination) or DRIVE.match(destination) or LITERAL_DRIVE.match(destination):
                        gaps.append("control-plane protection for the installer destination: sandbox denyWrite omitted "
                                    "(sandbox wildcard with no documented literal form, or unverified Windows path); "
                                    "not covered by the sandbox")
                    else:
                        literals.add(destination)
                if sys.platform == "darwin":
                    literals.update(join_path(b, ".claude/settings*.json") for b in bases)
                else:
                    literals.update(join_path(b.replace("\\", "/"), f".claude/{n}") for b in bases
                                    for n in ("settings.json", "settings.local.json"))
                    auto_report.append("autonomy: sandbox denyWrite glob is not used on this platform; only "
                                       ".claude/settings.json and settings.local.json are literal-denied, so other "
                                       ".claude/settings*.json names are not covered by the sandbox (Edit deny still "
                                       "applies to the built-in tool)")
                sandbox = {"enabled": True, **sandbox, "allowUnsandboxedCommands": False}
                sandbox.setdefault("filesystem", {})["denyWrite"] = sorted(literals)
                auto_report.append("autonomy: sandbox denyWrite covers the same control-plane literals plus the "
                                   ".codex/rules directory; allowUnsandboxedCommands is false; sandbox applies to "
                                   "shell commands only, so other tools rely on the Edit deny entries")
        else:
            warn_out.append("autonomy: control plane protection disabled by [autonomy] protect_control_plane = "
                            "false; the agent may edit its own permission files")
            auto_report.append("autonomy: control-plane protection is off")
            if active and not instructions:
                auto_report.append("autonomy: [autonomy] protect_instruction_files = false has no effect: "
                                   "protect_control_plane = false wins, so this generated config leaves "
                                   f"{RULE_FILE} not protected, like AGENTS.md, CLAUDE.md and every other "
                                   "control-plane file")
        if cfg.mode == "full":
            if protect:
                sandbox = {"enabled": True, "failIfUnavailable": True, **sandbox}
                auto_report.append("autonomy: sandbox.failIfUnavailable is true (full with protection; Claude Code "
                                   "2.1.83 or newer): when honored, Claude Code refuses to run instead of continuing "
                                   "unsandboxed, a native fail-closed but not a guarantee; documented exceptions such "
                                   "as hosted environments and managed settings can override it; runtime pending")
                if bash_ask:
                    sandbox["autoAllowBashIfSandboxed"] = False
                    auto_report.append("autonomy: a recorded whole-tool Bash ask exists; full still emits no ask entry "
                                       "and keeps defaultMode bypassPermissions, so it does not prompt there; "
                                       "sandbox.autoAllowBashIfSandboxed is set to false explicitly (it defaults to "
                                       "true before Claude Code 2.1.324) so the sandbox adds no auto-allow; runtime "
                                       "pending")
            wanted = {e: by for e, by in wanted.items() if "deny" in by.values()}
            wanted = {e: {s: d for s, d in by.items() if d == "deny"} for e, by in wanted.items()}

    final = {entry: max(by.values(), key=RANK.get) for entry, by in wanted.items()}
    overlap = C.overlaps(allows, {p: l for p, l in prompts.items() if final[bash_entry(p)] == "ask"}, "ask",
                          lambda a: bash_ok(a) and final.get(bash_entry(a)) == "allow")
    stricter = [a for a in (*cfg.deny["command_prefixes"], *prompts)
                if bash_ok(a) and final.get(bash_entry(a)) in ("ask", "deny")]
    code_exec = C.code_exec_warning(
        cfg, [(i, a) for i, a in enumerate(allows) if bash_ok(a) and final.get(bash_entry(a)) == "allow"], CODE_EXEC_NOTE,
        stricter)
    # A drive root cannot be anchored, so the anchoring warning would be false for it; it is reported as a gap.
    root_warning, basis = C.root_report(cfg, ROOT_EFFECT, anchor)
    conflicts = sorted({
        "conflict: identical entry requested as " + " vs ".join(sorted(f"{d} by {s}" for s, d in by.items()))
        + "; strictest kept"
        for by in wanted.values() if len(set(by.values())) > 1
    })
    perms = {key: sorted(e for e, d in final.items() if d == key) for key in LISTS}
    doc = {"permissions": {**extra, **perms}}
    if sandbox:
        doc["sandbox"] = sandbox
    snippet = json.dumps(doc, indent=2, ensure_ascii=True) + "\n"

    categories = []
    for cid in cfg.cats:
        # Distinct entries of this category that end up in the ask array after collapsing.
        n, k = sum(1 for e in catn.get(cid, {}) if final[e] == "ask"), skipped.get(cid, 0)
        if cfg.mode == "full":
            state = "no mode ask in full: no entries emitted; not enforced"
        elif cid in C.BUILTIN_PREFIXES:
            state = f"{plural(n, 'ask entry', 'ask entries')} from built-in prefixes and matchers; other effects not enforced"
        elif cid in C.BUILTIN:
            state = (f"semantic effect not enforced; {plural(n, 'explicit matcher entry', 'explicit matcher entries')} -> ask (partial)"
                     if n else "semantic effect with no explicit matcher: nothing emitted; not enforced")
        elif n:
            state = f"{plural(n, 'ask entry', 'ask entries')} from matchers; other effects not enforced"
        else:
            state = "no expressible matcher: nothing emitted; not enforced"
        if k and cfg.mode != "full":
            state += f"; {plural(k, 'built-in prefix', 'built-in prefixes')} covered by owner allow, not emitted"
        categories.append(f"category {labels[cid]}: {state}")

    network = []
    if autonomy and cfg.mode == "normal":
        if cfg.network_mode == "allowlist":
            network.append("network: allowlist: sandbox.network.allowedDomains pre-approves hosts from both "
                           "allow lists except denied hosts; other hosts may prompt; runtime pending")
            for i, host in enumerate(cfg.domains):
                status = ("also denied; omitted" if host in denied_hosts else
                          "emitted to sandbox.network.allowedDomains; runtime pending")
                network.append(f"network.allowed_domains[{i}]: {status}")
        else:
            network.append(f"network: {cfg.network_mode} not enforced: sandbox enabled without sandbox.network "
                           "keys; loaded rules and permission mode decide access to new hosts, which may prompt")
    else:
        state = "sandbox enabled" if sandbox.get("enabled") else "sandbox unchanged"
        network.append(f"network: {cfg.network_mode} not enforced: {state}, no sandbox network settings "
                       "generated; access depends on loaded rules and permission mode")
        network += [f"network.allowed_domains[{i}]: report-only; no sandbox or network rule generated; not enforced"
                    for i in range(len(cfg.domains))]
        unemitted += [f"network.allowed_domains[{i}]" for i in range(len(cfg.domains))]
    if cfg.deny["domains"]:
        network.append("always_deny.domains: WebFetch deny rules can also feed sandbox restrictions; "
                       "no general outbound block guaranteed")
    if isinstance(cfg.learned, list):
        notes = [f"learned_rules[{i}]: {LEARNED_TEXT[learned_state(e, now)]}" for i, e in enumerate(cfg.learned)]
        unemitted += [f"learned_rules[{i}]" for i in range(len(cfg.learned))]
    else:
        notes = ["learned_rules: not a list; ignored"]
        unemitted.append("learned_rules")
    counts = {key: len(perms[key]) for key in LISTS}
    warnings = []
    if counts["allow"]:
        warnings.append(
            f"{plural(counts['allow'], 'allow entry', 'allow entries')}: an allow entry acts on the entire native "
            "tool call, not per effect, so it can cover effects the matcher did not name."
        )
    # Report-only: scoped allow entries that an enabled sandbox may merge into its configuration.
    scope = [clause for prefix, clause in (
        ("WebFetch(domain:", "WebFetch(domain:...) allow rules may expand network access"),
        ("Edit(", "Edit(...) allow rules may expand file write access"),
    ) if any(e.startswith(prefix) for e in perms["allow"])]
    report = [f"mode: {cfg.mode}", f"entries: {counts['deny']} deny, {counts['ask']} ask, {counts['allow']} allow"]
    report += auto_report
    if presets:
        report.append(f"presets: {', '.join(presets)}: Bash allow entries; they run project code that these rules "
                      "do not check, and an identical deny or ask entry wins")
    report += code_exec + root_warning
    report += [f"WARNING: {w}" for w in warnings]
    if scope:
        report.append("WARNING: sandbox scope: with the sandbox enabled and these rules loaded, "
                      + "; ".join(scope) + ".")
    # One merged line in total, and only for rules whose entries really end up as allow after collapsing.
    broad = []
    for found, text in ((trees, "whole-tree path selectors {}: allow Read and Edit of everything beneath their anchor "
                                "(each workspace root when relative)"),
                        (servers, "MCP wildcard rules {}: allow every tool matching the pattern, including tools "
                                  "added later")):
        names = [f"{n}.{k}[{i}]" for (n, k, i), entries in found if any(final.get(e) == "allow" for e in entries)]
        if names:
            broad.append(text.format(", ".join(names)))
    if broad:
        report.append("WARNING: broad allow rules: " + "; ".join(broad) + "; review before merging.")

    if custom:
        report.append(f"WARNING: tool spelling: {', '.join(custom)}: not documented built-in tool names; emitted "
                      "exactly as written. Names match exactly, so a misspelled entry matches nothing (a "
                      "misspelled deny or ask blocks nothing); check spelling before merging.")
    report += basis
    report += conflicts + covered + overlap + categories
    report += ["not translated: " + g for g in gaps] + network + notes
    # An anchored workspace root that nothing was generated from did nothing: say so, and count it. A root counts as
    # used by where entries come from (a root-relative path selector, the autonomy directory lists, the
    # control-plane entries built on it), never by searching the generated text.
    reported = set()
    for i, root, kind in cfg.root_info:
        if not anchor(root) or root in reported or root in used_roots:
            continue
        reported.add(root)
        report.append(f"workspaces[{i}]: not used by any generated entry or key (no root-relative path selector "
                      "and no autonomy output is built on it); not enforced")
        unemitted.append(f"workspaces[{i}]")
    full, brief = C.reports(report, fixed_gaps(cfg.mode, autonomy),
                             plural(sum(counts.values()), "permission entry", "permission entries"), len(gaps),
                             len(unemitted))
    return SimpleNamespace(snippet=snippet, report=full, brief=brief, warnings=warnings + warn_out)


def autonomy_table(data):
    """(protect_control_plane, protect_instruction_files) flags; rejects auto requests and malformed [autonomy]
    tables."""
    table = data.get("autonomy")
    perms = data.get("permissions")
    errs = []
    for where, value in (("defaultMode", data.get("defaultMode")),
                         ("permissions.defaultMode", perms.get("defaultMode") if isinstance(perms, dict) else None),
                         ("autonomy.defaultMode", table.get("defaultMode") if isinstance(table, dict) else None)):
        if isinstance(value, str) and value.strip().lower() == "auto":
            errs.append(f"{where}: {AUTO_REFUSAL}")
    return C.autonomy_result(table, errs, ("protect_control_plane", "defaultMode"))


def build(path, now=None, autonomy=False, destination=None):
    """destination: the exact file the installer writes; the standalone generator cannot know it."""
    now = now or dt.datetime.now(dt.timezone.utc)
    return build_from_data(read_source(path), path, now, autonomy, destination, os.getcwd())


def build_from_data(data, path, now, autonomy, destination, cwd):
    """Translate an already loaded policy snapshot with the installer's context."""
    try:
        presets = PP.validate_presets(data.get("presets"))
    except ValueError as exc:
        raise Failure([str(exc)]) from None
    protect, instructions = autonomy_table(data)
    context = SimpleNamespace(config=os.path.abspath(path).replace("\\", "/"), cwd=cwd.replace("\\", "/"),
                              protect=protect, instructions=instructions, destination=destination.replace("\\", "/") if destination else None)
    return translate(C.parse(data, os.path.dirname(os.path.abspath(path))), now, presets, autonomy=autonomy,
                     context=context)


def render(result, verbose=False):
    return "\n".join((block("JSON SNIPPET", result.snippet),
                      block("COVERAGE REPORT", result.report if verbose else result.brief)))


def main(argv=None):
    C.cli_output()
    parser = argparse.ArgumentParser(description="Print a Claude Code permissions fragment and coverage report.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--autonomy", action="store_true",
                        help="also emit defaultMode and sandbox keys for the config mode (opt-in)")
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
