#!/usr/bin/env python3
"""Preview or install the generated Antigravity CLI settings fragment.

Usage: python3 -B tools/install_antigravity.py [--config agent-permission.toml]
           [--scope project|user] [--target-dir DIR] [--autonomy] [--apply] [--verbose]
(--config defaults to ./agent-permission.toml.)

Default is a preview: target, state (new file, unchanged or differs, by byte comparison only),
JSON snippet and coverage report (one summary line instead of the advisory notes unless --verbose),
no writes. --apply writes only agent-permission-kit.antigravity.settings.json in the chosen
directory (raw-byte timestamped .bak copy of a differing file, owner-only temp file, atomic
replace, byte-for-byte readback, also when unchanged). It never reads or writes
~/.gemini/antigravity-cli/settings.json or any other Antigravity file, and never prints existing
contents. Standard library only (Python 3.11 or newer).
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("install_antigravity.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import json
import os
import shlex
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import generate_antigravity as G  # noqa: E402

Failure = C.Failure
SETTINGS_NAME = G.SETTINGS_NAME
PREVIEW_NEXT_STEPS = (
    "Next steps: --apply is off by default; run it, or let an agent run it, only after you directly "
    "approve this exact change on the spot (hard rule 1). Review the fragment (new files are owner-only), "
    "then prefer loading it explicitly for a session with `agy --settings <file>` (Antigravity does not "
    "auto-load this filename). Or merge its permissions.allow, permissions.ask and permissions.deny arrays "
    "(and any autonomy keys) into ~/.gemini/antigravity-cli/settings.json by hand (this tool never reads "
    "or writes settings.json). For soft-guardrail rules, also place the rule block in "
    ".agents/rules/agent-permission.md with trigger: always_on and a description (see docs/adapters_antigravity.md)."
)


def apply_next_steps(target):
    cmd = f"agy --settings {shlex.quote(target)}"
    return (
        f"Next steps: load the fragment for a session with `{cmd}` (Antigravity does not auto-load this filename; "
        "new files are owner-only). Or merge its permissions.allow, permissions.ask and permissions.deny arrays "
        "(and any autonomy keys) into ~/.gemini/antigravity-cli/settings.json by hand (this tool never reads "
        "or writes settings.json). For soft-guardrail rules, also place the rule block in "
        ".agents/rules/agent-permission.md with trigger: always_on and a description (see docs/adapters_antigravity.md)."
    )


def readback(path):
    return C.inspect(path)[0]


def resolve_dir(args):
    repo_root = None
    if args.target_dir:
        directory = C.clean_path(args.target_dir)
    elif args.scope == "user":
        base = os.path.expanduser("~")
        if not os.path.isabs(base):
            raise Failure(["user scope: home directory is unknown"])
        directory = C.clean_path(os.path.join(base, ".gemini", "antigravity-cli"))
    else:
        repo_root = C.clean_path(C.git_toplevel())
        directory = C.clean_path(os.path.join(repo_root, ".agents"))
    if G.PROTECTED_NAMES & {p.lower() for p in Path(directory).parts}:
        raise Failure(["target: path names a protected Antigravity settings or config file; refused"])
    return directory, repo_root


def config_outside_repo(config_path, repo_root):
    if not repo_root:
        return False
    try:
        repo = os.path.normcase(os.path.realpath(repo_root))
        cfg_dir = os.path.normcase(os.path.realpath(os.path.dirname(os.path.abspath(config_path))))
        return os.path.commonpath((repo, cfg_dir)) != repo
    except ValueError:
        return True


def shown(path):
    return json.dumps(path, ensure_ascii=True)[1:-1]


def execute(result, directory, apply, verbose=False, note=None):
    new = result.snippet.encode("utf-8")
    if len(new) > C.MAX_RULES:
        raise Failure(["generated fragment is too large to read back for verification; nothing was written"])
    target = os.path.join(directory, SETTINGS_NAME)
    first_missing = C.check_chain(directory)
    old, info = (None, None) if first_missing else C.inspect(target)
    state = "new file" if old is None else "unchanged" if old == new else "differs"
    out = [
        f"mode: {'APPLY' if apply else 'PREVIEW (no files were written; add --apply to install)'}",
        f"target: {shown(target)}",
        f"state: {state}",
        note or "",
        G.block("JSON SNIPPET", result.snippet),
        G.block("COVERAGE REPORT", result.report if verbose else result.brief),
    ]
    if apply:
        backup = None
        if state != "unchanged":
            backup, created = C.install(
                directory, target, new, old, info, first_missing, name=SETTINGS_NAME, reader=readback, new_mode=0o600
            )
            out.append(f"created {created} missing director{'y' if created == 1 else 'ies'}" if created else "")
        if readback(target) != new:
            raise Failure(["verification FAILED: file on disk differs from the generated fragment"])
        out.append("verified: byte-for-byte readback matches the generated fragment")
        out.append(f"backup: {shown(backup)}" if backup else "backup: none (no previous file differed)")
        out.append("result: " + ("no-op, already up to date" if state == "unchanged" else "installed"))
    out.append(apply_next_steps(target) if apply else PREVIEW_NEXT_STEPS)
    return "\n".join(line for line in out if line)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview or install the generated Antigravity CLI settings fragment.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--target-dir", help="exact target directory (overrides --scope)")
    parser.add_argument("--autonomy", action="store_true", help="generate the opt-in autonomy settings for the TOML mode")
    parser.add_argument("--apply", action="store_true", help="write the fragment (default: preview)")
    parser.add_argument("--verbose", action="store_true", help=C.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        directory, repo_root = resolve_dir(args)
        target = os.path.join(directory, SETTINGS_NAME)
        if os.path.normcase(os.path.abspath(args.config)) == os.path.normcase(os.path.abspath(target)):
            raise Failure(["config and target refer to the same file; refused"])
        result = G.build(args.config, autonomy=args.autonomy, destination=target)
        note = (
            "note: --scope project targets the current Git repository, which does not contain --config; "
            "run from the intended repository or pass --target-dir if you meant a different directory."
            if config_outside_repo(args.config, repo_root) else None
        )
        text = execute(result, directory, args.apply, args.verbose, note=note)
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: I/O failure ({type(exc).__name__}); nothing was claimed as installed", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    if getattr(sys.stdout, "reconfigure", None):
        sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
