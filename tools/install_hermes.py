#!/usr/bin/env python3
"""Preview or install only the Hermes hook policy. Never edit config.yaml."""

import sys

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer required")
sys.dont_write_bytecode = True

import argparse
import json
import os
import stat
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import generate_hermes as G  # noqa: E402


def resolve_dir(args):
    if args.target_dir is not None:
        if not args.target_dir:
            raise C.Failure(["--target-dir must not be empty"])
        directory = args.target_dir
    else:
        if args.scope == "user":
            root = os.environ.get("USERPROFILE" if os.name == "nt" else "HOME", "")
            if not os.path.isabs(root):
                raise C.Failure(["user scope: absolute home directory required"])
        else:
            root = C.git_toplevel()
        directory = os.path.join(root, ".hermes", "agent-hooks")
    full = C.clean_path(directory)
    G.check_path(full)
    return full


def readback(path):
    return C.inspect(path)[0]


def execute(result, directory, apply, verbose=False):
    target = os.path.join(directory, G.POLICY_NAME)
    new = result.snippet.encode()
    if len(new) > C.MAX_RULES:
        raise C.Failure(["generated snapshot too large"])
    missing = C.check_chain(directory)
    old, info = (None, None) if missing else C.inspect(target)
    mode_change = info and os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600
    state = "new file" if old is None else "differs" if new != old or mode_change else "unchanged"
    lines = ["mode: " + ("APPLY" if apply else "PREVIEW (no files were written)"),
             "target: " + json.dumps(target), "state: " + state,
             "Snapshot mode: 0600 on POSIX. Review the complete diff before approving --apply.",
             G.render(result, verbose)]
    if apply:
        backup = None
        if state != "unchanged":
            backup, _ = C.install(directory, target, new, old, info, missing, G.POLICY_NAME,
                                  reader=readback, new_mode=0o600, preserve_mode=False)
        if readback(target) != new or (os.name == "posix" and stat.S_IMODE(os.lstat(target).st_mode) != 0o600):
            raise C.Failure(["verification FAILED: snapshot bytes or permissions differ"])
        lines.extend(["verified: byte-for-byte readback matches the policy",
                      "backup: " + (json.dumps(backup) if backup else "none"),
                      "result: " + ("installed" if state != "unchanged" else "no-op, already up to date")])
    lines.append("Manual step: review and merge config.yaml, then confirm the hook in a terminal. "
                 "See docs/adapters_hermes.md.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", default=C.DEFAULT_CONFIG)
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--target-dir")
    parser.add_argument("--autonomy", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Write only the reviewed JSON snapshot")
    parser.add_argument("--verbose", action="store_true", help=C.VERBOSE_HELP)
    args = parser.parse_args(argv)
    try:
        directory = resolve_dir(args)
        target = os.path.join(directory, G.POLICY_NAME)
        result = G.build(args.config, autonomy=args.autonomy, destination=target)
        text = execute(result, directory, args.apply, args.verbose)
    except C.Failure as exc:
        print(*exc.errors, sep="\n", file=sys.stderr)
        return 1
    except OSError:
        print("Hermes snapshot I/O failed. Check the target before retrying.", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print("WARNING:", warning, file=sys.stderr)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
