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
import datetime as dt
import difflib
import os
import re
import stat
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate_codex as G  # noqa: E402

Failure = G.Failure
RULES_NAME = G.RULES_NAME
CONFIG_NAME = "agent-permission-kit.config.toml"
MAX_RULES = 1 << 20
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


def is_link(info):
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & flag)


def clean_path(raw):
    """Absolute, unambiguous path text; symlinks are checked later, never resolved. One leading
    ./ (or .\\ on Windows) is accepted and dropped; any other '.' or '..' component is refused."""
    nt = os.name == "nt"
    if raw and re.match(r"\.[\\/](?![\\/])" if nt else r"\./(?!/)", raw):
        raw = raw[2:]
    if not raw or G.has_control(raw):
        raise Failure(["path: empty or contains control characters"])
    if any(p in (".", "..") for p in re.split(r"[\\/]" if nt else "/", raw)):
        raise Failure(["path: '.' and '..' components are ambiguous and refused"])
    if nt and ":" in os.path.splitdrive(raw)[1]:
        raise Failure(["path: alternate data stream syntax refused"])
    return raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw)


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


def check_chain(directory):
    """Index of the first missing component, or None; refuses links and non-directories."""
    parts = Path(directory).parts
    for i in range(1, len(parts) + 1):
        try:
            info = os.lstat(Path(*parts[:i]))
        except FileNotFoundError:
            return i
        if is_link(info):
            raise Failure([f"refusing symlink or reparse point at path component {i}"])
        if not stat.S_ISDIR(info.st_mode):
            raise Failure([f"path component {i} is not a directory"])
    return None


def inspect(path, limit=MAX_RULES, what="existing rules file"):
    """(bytes, lstat) of a safe regular file, (None, None) if absent; never follows links."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None, None
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise Failure(["refusing symlink, reparse point or non-regular file"])
    if info.st_nlink > 1:
        raise Failure(["refusing file with multiple hard links"])
    flags = os.O_RDONLY | sum(getattr(os, n, 0) for n in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"))
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISREG(opened.st_mode):
            raise Failure(["file changed while being checked"])
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise Failure([f"{what} is too large"])
    return data, info


def readback(path):
    return inspect(path)[0]


def write_backup(directory, data, name=RULES_NAME, reader=None):
    reader = reader or readback
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    for n in range(100):
        path = os.path.join(directory, f"{name}.{stamp}{'-%d' % n if n else ''}.bak")
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if reader(path) != data:
            raise Failure(["backup verification failed; target not replaced"])
        return path
    raise Failure(["could not create a unique backup name"])


def install(directory, target, new, old, info, first_missing, name=RULES_NAME, reader=None, new_mode=0o644):
    """Writes the rules file; returns (backup path or None, created dir count)."""
    parts = Path(directory).parts
    for i in range(first_missing or len(parts) + 1, len(parts) + 1):
        os.mkdir(Path(*parts[:i]))
        if is_link(os.lstat(Path(*parts[:i]))):
            raise Failure(["created directory is a link; refusing"])
    created = 0 if first_missing is None else len(parts) - first_missing + 1
    backup = write_backup(directory, old, name, reader) if old is not None and old != new else None
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new)
            handle.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode) if info else new_mode)
            os.fsync(handle.fileno())
        if check_chain(directory) is not None:
            raise Failure(["rules directory vanished during install"])
        _, now_info = inspect(target)
        if (now_info is None) != (info is None) or (
            info and (now_info.st_dev, now_info.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise Failure(["target changed during install; nothing replaced"])
        os.replace(tmp, target)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return backup, created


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
