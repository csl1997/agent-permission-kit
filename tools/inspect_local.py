#!/usr/bin/env python3
"""Read-only inventory of standard permission files and configured MCP names."""

import sys

if sys.version_info < (3, 11):
    sys.exit("inspect_local.py requires Python 3.11 or newer")
sys.dont_write_bytecode = True

import argparse
import json
import os
import re
import tomllib
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import hermes_gate  # noqa: E402

HERMES_PERSONA = ".hermes/SOUL.md"
AGY_MCP = ".gemini/config/mcp_config.json"
AGY_LEGACY_MCP = ".gemini/antigravity/mcp_config.json"
NORMAL_STATUSES = frozenset({"missing", "found", "legacy_link"})
PLATFORMS = {
    "codex": ("Codex", "Keep an existing config.toml. No replacement is needed."),
    "claude_code": ("Claude Code", "A settings fragment may need explicit loading."),
    "antigravity": ("Antigravity", "CLI settings do not change the desktop App sandbox."),
    "hermes": ("Hermes", "Static snapshot only. Check config.yaml and first hook confirmation manually. "
                         "Runtime unverified."),
}


def mapping(value):
    if not isinstance(value, dict):
        raise ValueError
    return value


def platform_mode(value, known):
    if not isinstance(value, str):
        raise ValueError
    return value if value in known else "unknown"


def server_summary(*groups):
    names = set()
    invalid = False
    for servers in groups:
        if not isinstance(servers, dict):
            invalid = True
            continue
        for key, entry in servers.items():
            # A label can also hide an absolute path after a space or colon.
            if (len(key) > 128 or re.search(r"[ :]/", key)
                    or not re.fullmatch(r"[\w@-][\w@.:/-]*(?: [\w@.:/-]+)*", key)
                    or not isinstance(entry, dict)):
                invalid = True
                continue
            names.add(key)
    if invalid and not names:
        raise ValueError
    result = {"mcp_servers": sorted(names)}
    if invalid:
        result["status"] = "partial"
    return result


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def invalid_constant(_):
    raise ValueError


def settings(text, kind, repo=None):
    data = mapping(json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant))
    if kind in ("mcp", "claude_account"):
        groups = [data.get("mcpServers", {})]
        if kind == "claude_account" and repo is not None and "projects" in data:
            # Look up only the two spellings of the supplied path, never resolve
            # project keys from the account file or use them as file paths.
            keys = {str(repo)}
            try:
                keys.add(str(repo.resolve()))
            except (OSError, RuntimeError):
                pass
            projects = mapping(data["projects"])
            if os.name == "nt":
                spellings = {os.path.normcase(key) for key in keys}
                keys = {key for key in projects if os.path.normcase(key) in spellings}
            for key in keys:
                entry = projects.get(key, {})
                groups.append(entry.get("mcpServers", {}) if isinstance(entry, dict) else None)
        return server_summary(*groups)
    perms = mapping(data.get("permissions", {}))
    result = {}
    for key in ("allow", "ask", "deny"):
        entries = perms.get(key, [])
        if not isinstance(entries, list) or not all(isinstance(x, str) for x in entries):
            raise ValueError
        result[key] = len(entries)
    if kind == "claude_code" and "defaultMode" in perms:
        result["mode"] = platform_mode(perms["defaultMode"], (
            "default", "manual", "acceptEdits", "plan", "dontAsk", "bypassPermissions", "auto"))
    if kind == "antigravity" and "agentMode" in data:
        result["mode"] = platform_mode(data["agentMode"], ("default", "accept-edits", "plan", "auto"))
    return result


QUOTED = re.compile(r'''"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'(?!')''')
YAML_SPECIAL = re.compile(r"""(?<!\S)#|(?<![^\s\[{:,-])['"]""")
DENY_ITEM = re.compile(rf"(?:{QUOTED.pattern}|[\w.-]+) *(?:, *|$)")


def yaml_body(line):
    """Only strip comments outside quotes. A continued quote obscures section boundaries."""
    start = 0
    while match := YAML_SPECIAL.search(line, start):
        if match[0] == "#":
            return line[:match.start()].rstrip()
        quoted = QUOTED.match(line, match.start())
        if not quoted:
            raise ValueError
        start = quoted.end()
    return line.rstrip()


def deny_count(value):
    if not value.startswith("[") or not value.endswith("]"):
        raise ValueError
    items = value[1:-1].strip()
    count = pos = 0
    while pos < len(items):
        item_match = DENY_ITEM.match(items, pos)
        if not item_match:
            raise ValueError
        count += 1
        pos = item_match.end()
    return count


def yaml_lines(text):
    """Skip unrelated sections but guard against fake headers in scalar content."""
    block_indent = None
    relevant = False
    for line in text.split("\n"):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None and indent > block_indent:
            continue
        block_indent = None
        body = yaml_body(line[indent:])
        if not body or (not indent and body in ("---", "...")):
            continue
        if body.startswith("\t") or "\r" in line.rstrip("\r"):
            raise ValueError
        if not relevant and (indent or body.startswith("- ")):
            if re.search(r"(?:^|: +|^- +)[|>][0-9+-]*$", body):
                block_indent = indent
            continue
        if body.startswith("- "):
            key, value = None, body[2:].strip()
        else:
            pair = re.fullmatch(r"(.+?):(?: +(.+))?", body)
            if not pair:
                raise ValueError
            key, value = pair[1].rstrip(), pair[2] or ""
            if QUOTED.fullmatch(key):
                key = key[1:-1]
            if not indent:
                relevant = key in ("approvals", "mcp_servers")
                if not relevant:
                    if value.startswith(("|", ">")):
                        block_indent = 0
                    yield 0, key, ""
                    continue
        # Unsupported syntax inside the selected mappings stays manual.
        if value.startswith(("|", ">", "&", "*", "!")) or any(
                value.startswith(left) and (len(value) < 2 or not value.endswith(right))
                for left, right in ("''", '""', "[]", "{}")):
            raise ValueError
        yield indent, key, value


def hermes(text):
    """Recognize only direct children of two block mappings, never nested values."""
    seen, servers, result = set(), {}, {}
    section = child = None
    width = subwidth = 0
    closed = nested = False
    needs_child = None
    for indent, key, value in yaml_lines(text):
        if needs_child is not None:
            if indent <= needs_child or key is None:
                raise ValueError
            needs_child = None
        if key is None:
            if section == "approvals" and child == "deny":
                if not nested or indent < width or (subwidth and indent != subwidth):
                    raise ValueError
                subwidth = indent
                result["deny"] += 1
            elif not nested or (indent <= width and not (section == "approvals" and indent in (0, width))):
                raise ValueError
            continue
        if not indent:
            section = key if key in ("mcp_servers", "approvals") else None
            if section:
                if key in seen or value not in ("", "{}"):
                    raise ValueError
                seen.add(key)
                width, child = 0, None
                closed = bool(value)
                if not closed:
                    needs_child = 0
            continue
        if not section:
            continue
        if closed or (width and indent < width):
            raise ValueError
        if width and indent > width:
            if not nested or indent < subwidth or (section == "approvals" and child in ("deny", "mode")):
                raise ValueError
            subwidth = subwidth or indent
            continue
        width, subwidth, child, nested = indent, 0, key, not value
        if section == "mcp_servers":
            if key in servers or (value and not re.fullmatch(r"\{[^{}]*\}", value)):
                raise ValueError
            if nested:
                needs_child = width
            servers[key] = {}
        elif key == "mode":
            if "mode" in result:
                raise ValueError
            mode_name = value[1:-1] if value.startswith(("'", '"')) else value
            if not mode_name or value.startswith(("[", "{")):
                raise ValueError
            result["mode"] = platform_mode(mode_name, ("manual", "smart", "off"))
        elif key == "deny":
            if "deny" in result:
                raise ValueError
            result["deny"] = deny_count(value) if value else 0
    if needs_child is not None:
        raise ValueError
    return {**result, **server_summary(servers)}


def summarize(raw, kind, repo=None):
    if kind == "hermes_policy":
        return {"mode": hermes_gate.parse_policy(raw)["mode"]}
    text = raw.decode("utf-8")
    if kind in ("policy", "codex"):
        data = tomllib.loads(text)
        if kind == "codex":
            return server_summary(data.get("mcp_servers", {}))
        if "mode" in data and data["mode"] not in C.MODES:
            raise ValueError
        return {"mode": data["mode"]} if "mode" in data else {}
    if kind == "hermes":
        return hermes(text)
    if kind in ("instructions", "persona", "rules"):
        marker = "<!-- shared:hard-rules:start -->" in text or "agent-permission-kit" in text
        if kind == "persona":
            return {"bytes": len(raw), "characters": len(text), "kit_marker": marker}
        if kind == "rules":
            return {"prefix_rules": len(re.findall(r"(?m)^[ \t]*prefix_rule[ \t]*\(", text)),
                    "kit_marker": marker or "# Generated by tools/generate_codex.py" in text}
        return {"kit_marker": marker}
    return settings(text, kind, repo)


def inspect_file(path, kind, repo=None):
    try:
        raw, _ = C.inspect(path)
        if raw is None:
            return {"status": "missing"}
        return {"status": "found", **summarize(raw, kind, repo)}
    except (C.Failure, OSError):
        return {"status": "skipped"}
    except (ValueError, RecursionError, OverflowError):
        return {"status": "manual" if kind == "hermes" else "unparsed"}


def inspect_path(root, relative, kind, repo=None):
    """Keep labels static, even for arbitrary rule filenames and read errors."""
    if not root.is_absolute():
        return {"status": "skipped"}
    path = root / relative
    try:
        if C.check_chain(path.parent) is not None:
            return {"status": "missing"}
        if not path.name.startswith("*"):
            return inspect_file(path, kind, repo)
        counts = {"files": 0, "kit_marker": False}
        if kind == "rules":
            counts["prefix_rules"] = 0
        errors = set()
        with os.scandir(path.parent) as entries:
            for entry in entries:
                if not entry.name.endswith(path.name[1:]):
                    continue
                item = inspect_file(entry.path, kind)
                if item["status"] != "found":
                    errors.add(item["status"])
                    continue
                counts["files"] += 1
                counts["kit_marker"] |= item["kit_marker"]
                if kind == "rules":
                    counts["prefix_rules"] += item["prefix_rules"]
        if errors:
            status = "unparsed" if errors == {"unparsed"} else "skipped"
            return {"status": "partial", **counts} if counts["files"] else {"status": status}
        return {"status": "found", **counts} if counts["files"] else {"status": "missing"}
    except (C.Failure, OSError):
        return {"status": "skipped"}


# Paths are relative to the selected scope. Only the two flat rule directories
# use a wildcard. Settings fragments are the installers' default destinations.
SOURCES = (
    ("policy", "~/", ".config/agent-permission/agent-permission.toml"),
    ("policy", "<repo>/", "agent-permission.toml"),
    ("codex", "~/", ".codex/config.toml"),
    ("codex", "<repo>/", ".codex/config.toml"),
    ("codex", "~/", ".codex/rules/*.rules", "rules"),
    ("codex", "<repo>/", ".codex/rules/*.rules", "rules"),
    ("claude_code", "~/", ".claude/settings.json"),
    ("claude_code", "~/", ".claude/agent-permission-kit.settings.json"),
    ("claude_code", "<repo>/", ".claude/settings.json"),
    ("claude_code", "<repo>/", ".claude/settings.local.json"),
    ("claude_code", "<repo>/", ".claude/agent-permission-kit.settings.json"),
    ("claude_code", "~/", ".claude.json", "claude_account"),
    ("claude_code", "<repo>/", ".mcp.json", "mcp"),
    ("antigravity", "~/", ".gemini/antigravity-cli/settings.json"),
    ("antigravity", "~/", ".gemini/antigravity-cli/agent-permission-kit.antigravity.settings.json"),
    ("antigravity", "<repo>/", ".agents/rules/*.md", "instructions"),
    ("antigravity", "<repo>/", ".agents/agent-permission-kit.antigravity.settings.json"),
    ("antigravity", "~/", ".gemini/GEMINI.md", "instructions"),
    ("antigravity", "~/", AGY_MCP, "mcp"),
    ("antigravity", "<repo>/", ".agents/mcp_config.json", "mcp"),
    ("antigravity", "~/", AGY_LEGACY_MCP, "mcp"),
    ("hermes", "~/", ".hermes/config.yaml"),
    ("hermes", "~/", HERMES_PERSONA, "persona"),
    ("hermes", "~/", hermes_gate.POLICY_REL, "hermes_policy"),
    ("hermes", "<repo>/", hermes_gate.POLICY_REL, "hermes_policy"),
)


def mark_legacy_link(home, rows):
    """Recognize the migration link only after scanning the new file independently."""
    by_path = {row["path"]: row for row in rows}
    old = by_path["~/" + AGY_LEGACY_MCP]
    if old["status"] != "skipped" or by_path["~/" + AGY_MCP]["status"] not in ("found", "partial"):
        return
    link, current = home / AGY_LEGACY_MCP, home / AGY_MCP
    try:
        if C.check_chain(link.parent) is not None or not link.is_symlink():
            return
        # Compare only the two expected spellings. Normalizing arbitrary ".."
        # segments could hide a detour through another link or a missing directory.
        target = os.readlink(link)
        if os.name == "nt":
            target = target.removeprefix("\\\\?\\")
        if os.path.normcase(target) in (os.path.normcase(current), os.path.normcase(os.path.relpath(current, link.parent))):
            old["status"] = "legacy_link"
    except (C.Failure, OSError):
        return  # Keep the original skipped status.


def inventory(repo, scope):
    roots = {}
    if scope != "project":
        roots["~/"] = Path(C.home_directory())
    if scope != "user":
        roots["<repo>/"] = Path(repo).absolute()
    files = {key: [] for key in ("policy", *PLATFORMS)}
    for platform, prefix, path, *override in SOURCES:
        if prefix in roots:
            item = inspect_path(roots[prefix], path, override[0] if override else platform, roots.get("<repo>/"))
            files[platform].append({"path": prefix + path, "default": "inherit", **item})

    if "~/" in roots:
        mark_legacy_link(roots["~/"], files["antigravity"])

    platforms = {}
    for key, (_, note) in PLATFORMS.items():
        rows = files[key]
        states = {row["status"] for row in rows}
        status = "not_scanned" if not rows else "missing"
        if states - NORMAL_STATUSES:
            status = "partial"
        elif "found" in states:
            status = "found"
        servers = sorted({name for row in rows for name in row.get("mcp_servers", [])})
        platforms[key] = {"status": status, "default": "inherit", "files": rows,
                          "mcp_servers": servers, "note": note}
    return {"scope": scope, "default": "inherit", "policies": files["policy"], "platforms": platforms}


def show_files(rows):
    for row in rows:
        if row["status"] == "missing":
            continue
        details = " ".join(f"{key}={value}" for key, value in row.items()
                           if key not in ("path", "default", "status", "mcp_servers"))
        print(f"  {row['path']}  {row['status']} {details}".rstrip())


def main():
    C.cli_output()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", default=".", help="target repository (default: current directory)")
    parser.add_argument("--scope", choices=("project", "user", "both"), default="both")
    parser.add_argument("--json", action="store_true", help="print a structured inventory")
    args = parser.parse_args()
    report = inventory(args.repo, args.scope)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    print(f"Read-only inventory ({args.scope}, default: inherit)")
    print("Policies" if any(row["status"] != "missing" for row in report["policies"]) else "Policies: missing")
    show_files(report["policies"])
    for key, platform in report["platforms"].items():
        print(f"\n{PLATFORMS[key][0]}: {platform['status']}")
        show_files(platform["files"])
        empty = {"partial": "unknown", "not_scanned": "outside scope"}.get(platform["status"], "none detected")
        print("  MCP (default: inherit):", ", ".join(platform["mcp_servers"]) or empty)
        print(" ", platform["note"])


if __name__ == "__main__":
    main()
