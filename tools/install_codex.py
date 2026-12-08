#!/usr/bin/env python3
"""Preview or install the generated Codex rules file.

Usage: python3 -B tools/install_codex.py [--config agent-permission.toml]
           [--scope project|user] [--target-dir DIR] [--autonomy] [--apply] [--verbose]
(--config defaults to ./agent-permission.toml.)

Default is a preview: unified diff, TOML snippet and coverage report (one
summary line instead of the advisory notes unless --verbose), no writes. --apply writes only agent_permission_kit.rules in the chosen rules
directory (timestamped .bak copy of a differing file, temp file, atomic
replace, byte-for-byte readback). With --autonomy it also writes the
independent config layer file agent-permission-kit.config.toml beside it the
same way; both targets are checked before either is written. It never reads or
writes config.toml or any other rules file. Standard library only (Python 3.11 or newer). The rules
directory must be owner-controlled: the checks below refuse symlinks, reparse
points, special files and hardlinks, but are no defense against a hostile
concurrent writer in that directory.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("install_codex.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import argparse
import difflib
import os
import subprocess
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate_codex as G  # noqa: E402
# Adapter-neutral file primitives live in _common; every name stays importable from this module.
from _common import MAX_RULES, check_chain, clean_path, inspect, is_link, readback  # noqa: E402,F401
import _common as C  # noqa: E402

Failure = G.Failure
RULES_NAME = G.RULES_NAME
CONFIG_NAME = "agent-permission-kit.config.toml"
NEXT_STEPS = (
    "Next steps (manual, by you): review the rules file, merge the TOML snippet into your own "
    "config.toml (this tool never touches it; avoid duplicate keys), trust the project if you used "
    "project scope, and restart Codex."
)
AUTONOMY_NEXT_STEPS = (
    "Next steps (manual, by you): review both files. Codex does not read " + CONFIG_NAME + " from this directory: "
    "copy or merge it yourself into a config layer (for example $CODEX_HOME/<name>.config.toml, activated with "
    "--profile <name>) or your config.toml, remove legacy sandbox keys across all layers, trust the project "
    "for the rules file separately, and restart Codex. Runtime behavior is unverified."
)


def git_toplevel():
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=os.getcwd(), capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(["project scope: git is unavailable"]) from None
    if proc.returncode != 0:
        raise Failure(["project scope: not inside a Git work tree (use --scope user or --target-dir)"])
    return proc.stdout.decode("utf-8", "replace").removesuffix("\n")


def resolve_dir(args):
    if args.target_dir:
        return clean_path(args.target_dir)
    if args.scope == "user":
        base = os.path.expanduser("~")
        if not os.path.isabs(base):
            raise Failure(["user scope: home directory is unknown"])
    else:
        base = git_toplevel()
    return clean_path(os.path.join(base, ".codex", "rules"))


# The default reader is this module's readback, looked up at call time, so replacing it here still
# reaches the backup verification.
def write_backup(directory, data, name=RULES_NAME, reader=None):
    return C.write_backup(directory, data, name, reader or readback)


def install(directory, target, new, old, info, first_missing, name=RULES_NAME, reader=None, new_mode=0o644):
    """Writes the rules file; returns (backup path or None, created dir count)."""
    return C.install(directory, target, new, old, info, first_missing, name, reader or readback, new_mode)


def diff_text(old, new, target):
    split = lambda b: [l if l.endswith("\n") else l + "\n" for l in b.decode("utf-8").splitlines(True)]
    name = "/dev/null" if old is None else target
    return "".join(difflib.unified_diff(split(old or b""), split(new), name, target + " (new)"))


def prepare(directory, name, text, first_missing):
    """Preflight of one output file: nothing is written."""
    new, target = text.encode("utf-8"), os.path.join(directory, name)
    old, info = (None, None) if first_missing else inspect(target, what=f"existing {name}")
    try:
        diff = diff_text(old, new, target)
    except UnicodeDecodeError:
        raise Failure([f"existing {name} is not UTF-8; refusing"]) from None
    state = "new file" if old is None else "unchanged" if old == new else "differs"
    return SimpleNamespace(name=name, target=target, new=new, old=old, info=info, state=state, diff=diff)


def run(result, directory, apply, autonomy=False, verbose=False):
    first_missing = check_chain(directory)
    items = [prepare(directory, RULES_NAME, result.rules, first_missing)]
    if autonomy:
        items.append(prepare(directory, CONFIG_NAME, result.snippet, first_missing))
    rules = items[0]
    out = [
        f"mode: {'APPLY' if apply else 'PREVIEW (no files were written; add --apply to install)'}",
        f"target: {rules.target}",
        f"state: {rules.state}",
    ]
    if autonomy:
        out += [f"config target: {items[1].target}", f"config state: {items[1].state}"]
    out.append(G.block("DIFF", rules.diff or "(no differences)\n"))
    if autonomy:
        out.append(G.block("CONFIG DIFF", items[1].diff or "(no differences)\n"))
    out += [G.block("TOML SNIPPET", result.snippet), G.block("COVERAGE REPORT", result.report if verbose else result.brief)]
    if apply:
        done = []
        try:
            for item in items:
                backup = None
                if item.state != "unchanged":
                    missing = check_chain(directory)
                    backup, created = install(directory, item.target, item.new, item.old, item.info, missing, name=item.name)
                    done.append(item.name)
                    out.append(f"created {created} missing director{'y' if created == 1 else 'ies'}" if created else "")
                label = "" if item is rules else "config "
                if readback(item.target) != item.new:
                    raise Failure([f"verification FAILED: {item.name} on disk differs from generated content"])
                out.append(f"{label}verified: byte-for-byte readback matches the generated "
                           + ("rules" if item is rules else "config layer"))
                out.append(f"{label}backup: {backup}" if backup else f"{label}backup: none (no previous file differed)")
                out.append(f"{label}result: " + ("no-op, already up to date" if item.state == "unchanged" else "installed"))
        except (Failure, OSError) as exc:
            if not done:
                raise
            detail = exc.errors if isinstance(exc, Failure) else [f"I/O failure ({type(exc).__name__})"]
            raise Failure([*detail, "partial install: already written (not rolled back): " + ", ".join(done)]) from None
    out.append(AUTONOMY_NEXT_STEPS if autonomy else NEXT_STEPS)
    return "\n".join(line for line in out if line)


def collides(source, target):
    if os.path.abspath(source) == os.path.abspath(target):
        return True
    try:
        return os.path.samefile(source, target)
    except OSError:
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview or install the generated Codex rules file.")
    parser.add_argument("--config", default=G.DEFAULT_CONFIG, help="path to agent-permission.toml (default: ./%(default)s)")
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--target-dir", help="exact rules directory (overrides --scope)")
    parser.add_argument("--autonomy", action="store_true",
                        help="also write the fixed config layer file " + CONFIG_NAME + " beside the rules file")
    parser.add_argument("--apply", action="store_true", help="write the rules file (default: preview)")
    parser.add_argument("--verbose", action="store_true", help=G.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        directory = resolve_dir(args)
        outputs = [os.path.join(directory, RULES_NAME), *([os.path.join(directory, CONFIG_NAME)] if args.autonomy else [])]
        if any(collides(args.config, out) for out in outputs):
            raise Failure(["config: the input file is also an output file of this run; refusing"])
        result = G.build(args.config, autonomy=args.autonomy, destinations=tuple(outputs) if args.autonomy else ())
        text = run(result, directory, args.apply, args.autonomy, args.verbose)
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
