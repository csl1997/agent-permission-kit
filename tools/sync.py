#!/usr/bin/env python3
"""Preview or apply the generated permissions for several targets in one run.

Usage: python3 -B tools/sync.py [--config agent-permission.toml] [--target NAME[,NAME...]]...
           [--scope project|user] [--target-dir DIR] [--autonomy] [--apply] [--verbose]
(--config defaults to ./agent-permission.toml.)

All four targets run their installers. Hermes config.yaml still needs a manual merge.
Names come from --target (repeatable, comma-separated, first-seen order, which
replaces the list) or else from the top-level sync_targets array of the config;
there are no default targets. --scope (default project), --target-dir,
--autonomy, --apply and --verbose are forwarded unchanged to every automated
installer. --target-dir is accepted only with exactly one automated target
after deduplication; otherwise the run fails
before anything is dispatched. Each target prints a "=== name ===" heading,
then its own output unchanged; the run ends with a one-line summary and exits
non-zero if any automated target failed, after all targets have run. Standard
library only (Python 3.11 or newer).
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
import generate_antigravity as GAG  # noqa: E402  (protected-path checks)
import generate_claude_code as GCC  # noqa: E402  (read_source: protected-path and link checks)
import generate_hermes as GH  # noqa: E402
from install_antigravity import config_outside_repo  # noqa: E402

Failure = C.Failure
TOOLS = Path(__file__).resolve().parent
AUTOMATED = {
    "codex": "install_codex.py",
    "claude_code": "install_claude_code.py",
    "antigravity": "install_antigravity.py",
    "hermes": "install_hermes.py",
}
MANUAL_GUIDES = {}
CHOICES = tuple(AUTOMATED)


def cli_names(values):
    """Names of all --target values in first-seen order, commas split and whitespace trimmed."""
    return list(dict.fromkeys(name.strip() for value in values for name in value.split(",")))


def read_source(path):
    return C.load_toml(read_source_bytes(path))


def read_source_bytes(path):
    """Apply the strictest installer source checks before reading any bytes."""
    full = C.clean_path(path)
    parts = {p.lower() for p in Path(full).parts}
    if not full.lower().endswith(".toml") or ".claude" in parts or GCC.PROTECTED & parts:
        raise Failure(["config: must be a .toml file outside any .claude or settings location"])
    if GAG.PROTECTED_DIRS & parts or GAG.PROTECTED_NAMES & parts:
        raise Failure(["config: must be a .toml file outside any .gemini, antigravity-cli, .claude or settings location"])
    GH.check_path(full)
    if ".hermes" in parts:
        raise Failure(["config: expected a .toml outside platform settings"])
    return GCC.read_source_bytes(path)


def resolve(args):
    """Validated target names: the CLI list replaces sync_targets; unknown names are refused.

    The config is opened here only when no --target is given, and then through the strictest source
    reader of the installers, so selecting targets never reads a path an installer would refuse."""
    if args.target:
        names, source = cli_names(args.target), "--target"
    else:
        names, source = read_source(args.config).get("sync_targets", []), "sync_targets"
    if not names:
        raise Failure(["no targets: pass --target NAME[,NAME...] or set sync_targets in the config; "
                       "allowed values: " + ", ".join(CHOICES)])
    errs = [f"{source}: unknown or empty target name {C.safe(name)}; allowed values: {', '.join(CHOICES)}"
            for name in names if name not in CHOICES]
    if errs:
        raise Failure(errs)
    return names


def run_automated(target, args):
    script = str(TOOLS / AUTOMATED[target])
    command = [sys.executable, "-B", script, f"--config={args.config}", "--scope", args.scope]
    if args.target_dir is not None:
        command.append(f"--target-dir={args.target_dir}")
    command += [flag for flag, on in (("--autonomy", args.autonomy), ("--apply", args.apply),
                                      ("--verbose", args.verbose)) if on]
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
    C.cli_output()
    parser = argparse.ArgumentParser(description="Preview or apply the generated permissions for several targets in one run.")
    parser.add_argument("--config", default=C.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--target", action="append",
                        help="target name or comma-separated names, repeatable; replaces sync_targets "
                             "(allowed: " + ", ".join(CHOICES) + ")")
    parser.add_argument("--scope", choices=("project", "user"), default="project",
                        help="installer scope (default: %(default)s)")
    parser.add_argument("--target-dir",
                        help="exact output directory (overrides --scope); allowed only with exactly one "
                             "automated target after deduplication")
    parser.add_argument("--autonomy", action="store_true", help="forward --autonomy to the installers")
    parser.add_argument("--apply", action="store_true",
                        help="write the files (default: preview). Only run --apply after human approval of the "
                             "exact changes. The human reviews the complete diff and directly approves it before "
                             "running --apply or directing an authorized agent to run it.")
    parser.add_argument("--verbose", action="store_true", help="forward --verbose (full coverage report) to the installers")
    args = parser.parse_args(argv)
    try:
        if args.target_dir == "":
            raise Failure(["--target-dir must not be empty; omit it to use --scope, or give a directory"])
        names = resolve(args)
        if args.target_dir is not None and len(names) != 1:
            raise Failure([f"--target-dir needs exactly one automated target ({', '.join(AUTOMATED)}) after "
                           f"deduplication; got {len(names)}"])
    except Failure as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    if args.scope == "project" and args.target_dir is None:
        try:
            outside = config_outside_repo(args.config, C.git_toplevel())
        except (Failure, OSError):
            outside = False  # Leave project lookup errors to the individual installers.
        if outside:
            print('note: --config is outside the current Git repository. Project output stays in this repository. '
                  'workspaces = ["."] resolves relative to the TOML directory.', file=sys.stderr)
    done = failed = 0
    for name in names:
        print(f"=== {name} ===")
        if run_automated(name, args):
            done += 1
        else:
            failed += 1
    print(f"Summary: {done} succeeded, {failed} failed, 0 manual guides")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
