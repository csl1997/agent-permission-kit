#!/usr/bin/env python3
"""Preview or install the generated Claude Code settings fragment.

Usage: python3 -B tools/install_claude_code.py [--config agent-permission.toml]
           [--scope project|user] [--target-dir DIR] [--autonomy] [--apply] [--verbose]
(--config defaults to ./agent-permission.toml.)

Default is a preview: target, state (new file, unchanged or differs, by byte
comparison only), JSON snippet and coverage report (one summary line instead of
the advisory notes unless --verbose), no writes. --apply writes
only agent-permission-kit.settings.json in the chosen directory (raw-byte
timestamped .bak copy of a differing file, owner-only temp file, atomic replace,
byte-for-byte readback, also when unchanged). It never reads or writes
settings.json, .claude.json or any other Claude file, and never prints existing
contents. Standard library only (Python 3.11 or newer). The target directory
must be owner-controlled: the checks refuse symlinks, reparse points, special
files and hardlinks, but are no defense against a hostile concurrent writer.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("install_claude_code.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import json
import os
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import generate_claude_code as G  # noqa: E402

# Adapter-neutral helpers. IC remains a module-visible alias of the same module for compatibility.
IC = C
Failure = C.Failure
SETTINGS_NAME = G.SETTINGS_NAME
NEXT_STEPS = (
    "Next steps: --apply is off by default; run it, or let an agent run it, only after you directly "
    "approve this exact change on the spot (hard rule 1). Review the fragment (new files are owner-only), "
    "then prefer loading the whole JSON file "
    "explicitly with one Claude Code --settings option (the fragment is not loaded automatically from this "
    "file name). Or merge it by hand: its permissions.allow, permissions.ask and permissions.deny arrays "
    "(and any sandbox or other keys) into your own settings.json (this tool never reads or writes it; keep "
    "your other keys, avoid duplicates and remove stale entries from earlier fragments)."
)


def readback(path):
    return C.inspect(path)[0]


def resolve_dir(args):
    if args.target_dir:
        directory = C.clean_path(args.target_dir)
    else:
        if args.scope == "user":
            base = os.path.expanduser("~")
            if not os.path.isabs(base):
                raise Failure(["user scope: home directory is unknown"])
        else:
            base = C.git_toplevel()
        directory = C.clean_path(os.path.join(base, ".claude"))
    if G.PROTECTED & {p.lower() for p in Path(directory).parts}:
        raise Failure(["target: path names a Claude settings or account file; refused"])
    return directory


def shown(path):
    return json.dumps(path, ensure_ascii=True)[1:-1]


def execute(result, directory, apply, verbose=False):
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
    out.append(NEXT_STEPS)
    return "\n".join(line for line in out if line)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview or install the generated Claude Code settings fragment.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--target-dir", help="exact target directory (overrides --scope)")
    parser.add_argument("--autonomy", action="store_true", help="generate the opt-in autonomy settings for the TOML mode")
    parser.add_argument("--apply", action="store_true", help="write the fragment (default: preview)")
    parser.add_argument("--verbose", action="store_true", help=C.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        directory = resolve_dir(args)
        # The fragment protects its own exact destination (with --autonomy and control-plane protection).
        result = G.build(args.config, autonomy=args.autonomy, destination=os.path.join(directory, SETTINGS_NAME))
        text = execute(result, directory, args.apply, args.verbose)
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
