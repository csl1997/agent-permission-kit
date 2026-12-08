#!/usr/bin/env python3
"""Preview the generated permissions for several targets in one run.

Usage: python3 -B tools/sync.py [--config agent-permission.toml] [--target NAME[,NAME...]]...
(--config defaults to ./agent-permission.toml.)

Targets: codex and claude_code run their installer as a preview (nothing is
written); antigravity and hermes are manual guides only and generate nothing.
Names come from --target (repeatable, comma-separated, first-seen order, which
replaces the list) or else from the top-level sync_targets array of the config;
there are no default targets. Each target prints a "=== name ===" heading, then
its own output unchanged; the run ends with a one-line summary and exits
non-zero if any automated target failed. Standard library only (Python 3.11 or
newer).
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("sync.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import os
import subprocess
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402

Failure = C.Failure
TOOLS = Path(__file__).resolve().parent
AUTOMATED = {"codex": "install_codex.py", "claude_code": "install_claude_code.py"}
MANUAL_GUIDES = {"antigravity": "docs/adapters_antigravity.md", "hermes": "docs/adapters_hermes.md"}
CHOICES = (*AUTOMATED, *MANUAL_GUIDES)
MANUAL_NOTE = "Manual guide only; no files generated."


def cli_names(values):
    """Names of all --target values in first-seen order, commas split and whitespace trimmed."""
    return list(dict.fromkeys(name.strip() for value in values for name in value.split(",")))


def resolve(args, data):
    """Validated target names: the CLI list replaces sync_targets; unknown names are refused."""
    if args.target:
        names, source = cli_names(args.target), "--target"
    else:
        names, source = data.get("sync_targets", []), "sync_targets"
    if not names:
        raise Failure(["no targets: pass --target NAME[,NAME...] or set sync_targets in the config; "
                       "allowed values: " + ", ".join(CHOICES)])
    errs = [f"{source}: unknown or empty target name {C.safe(name)}; allowed values: {', '.join(CHOICES)}"
            for name in names if name not in CHOICES]
    if errs:
        raise Failure(errs)
    return names


def run_automated(target, config):
    script = str(TOOLS / AUTOMATED[target])
    # The preview reads the user scope so the run does not depend on the working directory being a Git work tree.
    command = [sys.executable, "-B", script, "--config", config, "--scope", "user"]
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        code = subprocess.run(command, check=False).returncode
    except OSError as exc:
        print(f"error: {target}: could not start the installer ({type(exc).__name__})", file=sys.stderr)
        return False
    if code != 0:
        print(f"error: {target}: installer exited with status {code}", file=sys.stderr)
    return code == 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview the generated permissions for several targets in one run.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--target", action="append",
                        help="target name or comma-separated names, repeatable; replaces sync_targets "
                             "(allowed: " + ", ".join(CHOICES) + ")")
    args = parser.parse_args(argv)
    try:
        names = resolve(args, C.read_config(args.config))
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    done = failed = manual = 0
    for name in names:
        print(f"=== {name} ===")
        if name in MANUAL_GUIDES:
            print(f"{MANUAL_NOTE} See {MANUAL_GUIDES[name]}.")
            manual += 1
        elif run_automated(name, args.config):
            done += 1
        else:
            failed += 1
    print(f"Summary: {done} succeeded, {failed} failed, {manual} manual guides")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
