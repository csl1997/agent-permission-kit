"""Adapter-neutral helpers shared by the generators and installers.

Safe config reading and validation, learned rule status, the shared shape of
the [autonomy] table check, coverage report helpers, quoted string literals,
the safe file primitives (path checks, no-follow reads, verified backups,
atomic replace) and the Git work tree lookup for project scope. Import only;
it has no command line, and platform-specific checks stay in each adapter.
Standard library only
(Python 3.11 or newer). Diagnostics name fields and indexes, never raw input
values.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("_common.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import datetime as dt
import difflib
import json
import ntpath
import os
import re
import stat
import subprocess
import tempfile
import tomllib
import unicodedata
from pathlib import Path
from types import SimpleNamespace

MODES = ("strict", "normal", "full")
NETWORK_MODES = ("unrestricted", "allowlist", "offline")
# Include advisory settings and both adapters' options: a single file can target either.
TOP_LEVEL_FIELDS = frozenset({
    "mode", "workspaces", "presets", "temp_file_patterns", "acknowledge_code_exec",
    "approval_timeout_seconds", "learned_rules", "sync_targets", "network",
    "always_allow", "always_deny", "dangerous_categories", "learning", "notify",
    "autonomy", "codex_allow_outside_sandbox",
})
BUILTIN = ("delete_non_temp", "git_push", "external_message", "payment")
SELECTORS = ("command_prefixes", "paths", "domains", "tools", "categories")
MATCHERS = SELECTORS[:4]
# Command names only; nothing is executed. Built-ins without an entry
# (external_message, payment) have no command prefix.
BUILTIN_PREFIXES = {
    "delete_non_temp": (("rm",), ("rmdir",), ("unlink",), ("git", "clean"), ("git", "rm")),
    "git_push": (("git", "push"),),
}
# Leading command names (or name plus subcommand) that run arbitrary code; matched on the
# base name of the first token, never on trailing tokens. Shared by both adapters.
CODE_EXEC = (
    ("python",), ("python3",), ("node",), ("bash",), ("sh",), ("zsh",), ("npx",), ("uv", "run"), ("make",),
    ("perl",), ("ruby",), ("deno",), ("bun",), ("pwsh",), ("powershell",), ("php",), ("lua",), ("env",), ("py",),
)
# Versioned interpreter names (python3.12) count as python3; exact digits only, so pyfake is not matched.
CODE_EXEC_VERSIONED = re.compile(r"python3\.[0-9]+", re.ASCII)
BROAD_ROOT = re.compile(r"/|~/|[A-Za-z]:[\\/]")
BROAD_NAMES = {"/": "filesystem root", "~/": "home directory"}
CATEGORY_ID = re.compile(r"[a-z][a-z0-9_]*", re.ASCII)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
DEFAULT_CONFIG = "agent-permission.toml"
MAX_CONFIG = 1 << 20
MAX_RULES = 1 << 20
ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
VERBOSE_HELP = "print the full coverage report with every advisory note (default: one summary line instead)"


class Failure(Exception):
    """Fatal problems; messages name fields and indexes, never raw values."""

    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = list(errors)


def cli_output():
    """Keep redirected CLI output in UTF-8 even on legacy system code pages."""
    for stream in (sys.stdout, sys.stderr):
        if getattr(stream, "reconfigure", None):
            stream.reconfigure(encoding="utf-8")


def home_directory():
    """Use the native profile variable. Never fall through to another user's profile."""
    return os.environ.get("USERPROFILE" if os.name == "nt" else "HOME", "")


def safe(value, limit=60):
    text = json.dumps(value, ensure_ascii=True)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def has_control(text, allowed=""):
    return any(unicodedata.category(c) in ("Cc", "Cs") and c not in allowed for c in text)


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
    """(kind, parts): kind is 'bad', 'broad' (/, ~/ or a drive root), 'ok' (absolute) or 'relative'."""
    if has_control(root):
        return "bad", []
    if root == ".":
        return "relative", []  # exactly the config file's directory; '.' inside a root stays refused
    if BROAD_ROOT.fullmatch(root):
        return "broad", []
    prefix = re.match(r"(~/|/|[A-Za-z]:[\\/])", root)
    if not prefix and (root.startswith(("~", "\\")) or (os.name != "nt" and "\\" in root)):
        return "bad", []  # ~user forms, rooted or separator-ambiguous relative forms
    parts = [p for p in re.split(r"[\\/]+", root[prefix.end() :] if prefix else root) if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return "bad", []
    return ("ok" if prefix else "relative"), parts


def parse(data, base):
    """Returns a validated settings namespace, or raises Failure. Relative roots are joined
    lexically to base (the config file's directory); nothing is resolved on disk."""
    errs = []
    # Report the position and only known schema names, never arbitrary input keys or values.
    for index, key in enumerate(data):
        if key not in TOP_LEVEL_FIELDS:
            matches = difflib.get_close_matches(key, TOP_LEVEL_FIELDS, n=1, cutoff=0.8)
            hint = f"; did you mean {matches[0]}?" if matches else ""
            errs.append(f"config: unknown top-level field at index {index}{hint}")
    mode = data.get("mode")
    if mode not in MODES:
        errs.append("mode: must be strict, normal or full")
    ack = data.get("acknowledge_code_exec", False)
    if not isinstance(ack, bool):
        errs.append("acknowledge_code_exec: must be true or false")
    if "workspaces" not in data:
        errs.append("workspaces: required")
    elif data["workspaces"] == []:
        errs.append("workspaces: must contain at least one root")
    if "approval_timeout_seconds" in data:
        timeout = data["approval_timeout_seconds"]
        if type(timeout) is not int or timeout <= 0:
            errs.append("approval_timeout_seconds: must be a positive integer")
    roots, root_info = [], []
    for i, root in enumerate(strings(data.get("workspaces"), "workspaces", errs)):
        kind, parts = root_kind(root)
        if kind == "bad":
            errs.append(f"workspaces[{i}]: unsafe root (control characters, '.', '..', ADS or ambiguous form)")
            continue
        effective = os.path.join(base, *parts) if kind == "relative" else root
        roots.append(effective)
        root_info.append((i, effective, kind))
    allow = selectors(data.get("always_allow"), "always_allow", SELECTORS, errs)
    deny = selectors(data.get("always_deny"), "always_deny", SELECTORS, errs)
    for section, name in ((allow, "always_allow"), (deny, "always_deny")):
        section["domains"] = hosts(section["domains"], f"{name}.domains", errs)
    network = data.get("network", {})
    if not isinstance(network, dict):
        errs.append("network: must be a table")
        network = {}
    if network.keys() - {"mode", "allowed_domains"}:
        errs.append("network: unknown field(s); expected mode and allowed_domains")
    domains = hosts(network.get("allowed_domains"), "network.allowed_domains", errs)
    network_mode = network.get("mode")
    if "network" not in data:
        network_mode = "allowlist" if allow["domains"] else "unrestricted"
    elif network_mode not in NETWORK_MODES:
        errs.append('network.mode: explicitly set [network] mode = "unrestricted" | "allowlist" | "offline"')
    if network_mode == "allowlist" and not (domains or allow["domains"]):
        errs.append("network.mode: allowlist requires at least one host in network.allowed_domains or "
                    "always_allow.domains; use offline or unrestricted instead")
    if network_mode == "offline" and (domains or allow["domains"]):
        errs.append("network.mode: offline conflicts with nonempty network.allowed_domains or always_allow.domains")
    if network_mode == "unrestricted" and domains:
        errs.append('network.allowed_domains: use network.mode = "allowlist" for a nonempty list')
    cats = {}
    raw = data.get("dangerous_categories", {})  # an absent table, or category, means none
    if not isinstance(raw, dict):
        errs.append("dangerous_categories: must be a table")
        raw = {}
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
        mode=mode, roots=list(dict.fromkeys(roots)), root_info=root_info, domains=domains,
        allow=allow, deny=deny, cats=cats, learned=learned, ack=ack,
        network_mode=network_mode, net_explicit="network" in data,
        allowlist=list(dict.fromkeys([*domains, *allow["domains"]])) if network_mode == "allowlist" else [],
        # Raw presence, even an empty list; used only by the full-autonomy network decision.
        allow_domains_explicit=isinstance(data.get("always_allow"), dict) and "domains" in data["always_allow"],
    )


def read_config(path):
    try:
        if os.name == "nt":
            path = clean_path(os.fspath(path))
            check_chain(os.path.dirname(path))
        raw, _ = inspect(path, limit=MAX_CONFIG, what="config")
        if raw is None:
            raise Failure(["config: unreadable"])
    except OSError:
        raise Failure(["config: unreadable"]) from None
    return load_toml(raw)


def load_toml(raw):
    """Parsed TOML of config bytes already read safely by the caller; UTF-8 only."""
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Failure(["config: malformed TOML (or not UTF-8)"]) from None
    if "sync_targets" in data:
        check_sync_targets(data["sync_targets"])
    return data


def check_sync_targets(value):
    """Shape of the top-level sync_targets key only: an array of distinct nonempty strings. Names are not interpreted."""
    if not isinstance(value, list):
        raise Failure(["sync_targets: must be an array of strings"])
    errs, seen = [], set()
    for i, item in enumerate(value):
        if not isinstance(item, str):
            errs.append(f"sync_targets[{i}]: must be a string")
        elif not item.strip():
            errs.append(f"sync_targets[{i}]: must not be empty")
        elif item in seen:
            errs.append(f"sync_targets[{i}]: duplicate entry")
        else:
            seen.add(item)
    if errs:
        raise Failure(errs)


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


def autonomy_result(table, errs, fields):
    """(protect_control_plane, protect_instruction_files) flags of the [autonomy] table, both true by default.
    errs holds the adapter's own diagnostics, which keep their place before the shared shape and type checks;
    fields are the keys that adapter accepts there, and both shared flags are accepted for every adapter."""
    flags = ("protect_control_plane", "protect_instruction_files")
    if table is not None and not isinstance(table, dict):
        errs.append("autonomy: must be a table")
    elif isinstance(table, dict):
        if set(table) - {*fields, *flags}:
            errs.append("autonomy: unknown field(s)")
        for key in flags:
            if not isinstance(table.get(key, True), bool):
                errs.append(f"autonomy.{key}: must be true or false")
    if errs:
        raise Failure(errs)
    return tuple(table.get(key, True) if isinstance(table, dict) else True for key in flags)


def literal(text):
    """Double-quoted string with backslash, quote, newline, return and tab escaped."""
    return '"' + "".join(ESCAPES.get(c, c) for c in text) + '"'


# --- shared report helpers --------------------------------------------------------


def root_report(cfg, effect, applies=None):
    """(one leading warning line or none, basis lines) for broad and relative roots, by index.
    applies(root), when given, keeps only the broad roots the effect is true for."""
    broad = [f"workspaces[{i}] ({BROAD_NAMES.get(r, 'drive root')})" for i, r, kind in cfg.root_info
             if kind == "broad" and (applies is None or applies(r))]
    warning = [f"WARNING: broad workspace root: {', '.join(broad)}: {effect}"] if broad else []
    basis = [f"workspaces[{i}]: relative root resolved lexically against the config file's directory "
             "(symlinks are not resolved; the working directory is not used)"
             for i, _, kind in cfg.root_info if kind == "relative"]
    return warning, basis


def covering(argv, allows, usable=None):
    """Index of the first owner allow whose tokens are a prefix of argv (identity included), or None."""
    for j, a in enumerate(allows):
        if (usable is None or usable(a)) and tuple(argv[: len(a)]) == tuple(a):
            return j
    return None


def overlaps(allows, prompts, word, usable=None):
    """Report lines for owner allows narrower than a broader emitted prompt; both entries stay."""
    return [
        f"conflict: overlap: always_allow.command_prefixes[{j}] is narrower than the {label} {word}; "
        f"both are emitted and the broader {word} still applies to matching commands"
        for j, a in enumerate(allows) if usable is None or usable(a)
        for p, label in prompts.items() if len(p) < len(a) and tuple(a[: len(p)]) == tuple(p)
    ]


def code_exec_name(argv, stricter=()):
    """Recognized code-execution prefix that argv starts with or would cover, or None. The check runs on
    the intersection of argv and that prefix; a stricter emitted prefix covering the whole intersection
    removes the hit, while a narrower one does not."""
    name = re.split(r"[\\/]", argv[0])[-1].lower().removesuffix(".exe")
    tokens = ("python3" if CODE_EXEC_VERSIONED.fullmatch(name) else name, *argv[1:])
    for prefix in CODE_EXEC:
        n = min(len(prefix), len(tokens))
        if tuple(tokens[:n]) != prefix[:n]:
            continue
        both = (*argv, *prefix[len(argv):])
        if not any(tuple(both[: len(s)]) == tuple(s) for s in stricter):
            return name if len(prefix) == 1 else " ".join(prefix)
    return None


def code_exec_warning(cfg, items, note, stricter=()):
    """One consolidated report line for effective allows of code-execution prefixes; report only.
    stricter holds the emitted argv prefixes whose decision beats allow."""
    hits = [(i, name) for i, argv in items if (name := code_exec_name(argv, stricter))]
    if cfg.ack or not hits:
        return []
    listed = ", ".join(f"always_allow.command_prefixes[{i}] ({safe(name)})" for i, name in hits)
    return [
        f"WARNING: high risk: arbitrary code execution: {listed} allow an interpreter, shell or task runner "
        "that can run any code. Deletes, git push or external messages done indirectly by that code may not "
        f"hit a separate ask or prompt rule. {note} Top-level acknowledge_code_exec = true silences only this "
        "warning; rules are not changed."
    ]


def summary_line(translated, untranslated, hidden, omitted=None):
    """The default report's closing line in place of the advisory list; --verbose prints the list instead.
    omitted, when given, is the adapter's count of requested items that produced no output."""
    skipped = "" if omitted is None else (
        f"{omitted} requested item(s) not emitted (untranslatable, report-only or dropped by the mode; "
        "see the lines above); ")
    return (f"summary: {translated} emitted (in the generated config only; active runtime rules not verified); "
            f"{skipped}{untranslated} 'not translated:' diagnostic(s) (other omissions are shown in their own lines); "
            f"{hidden} advisory note(s) hidden (rerun with --verbose for the full list)")


def reports(lines, advisories, translated, untranslated, omitted=None):
    """(full report, default report): the same lines, ending in the advisory list or in one summary line."""
    full = lines + ["advisory: " + g for g in advisories]
    brief = lines + [summary_line(translated, untranslated, len(advisories), omitted)]
    return "\n".join(full) + "\n", "\n".join(brief) + "\n"


def block(title, body):
    return f"----- BEGIN {title} -----\n{body}----- END {title} -----\n"


# --- project scope ----------------------------------------------------------------


def git_toplevel(cwd=None):
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd or os.getcwd(), capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Failure(["project scope: git is unavailable"]) from None
    if proc.returncode != 0:
        raise Failure(["project scope: not inside a Git work tree (use --scope user or --target-dir)"])
    path = proc.stdout.decode("utf-8", "replace").removesuffix("\n").removesuffix("\r")
    if not Path(path).is_absolute():
        raise Failure(["project scope: expected an absolute Git root"])
    return os.path.normpath(clean_path(path))


# --- safe file primitives ---------------------------------------------------------


def is_link(info):
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & flag)


def windows_path(raw):
    """Accept local drive paths and ordinary relative paths, never drive-relative or device paths."""
    drive, tail = ntpath.splitdrive(raw)
    if ((drive and not re.fullmatch("[a-zA-Z]:", drive))
            or bool(drive) != tail.startswith(("/", "\\"))
            or ":" in tail or any(p.endswith((" ", ".")) and p not in (".", "..")
                                  for p in re.split(r"[\\/]", tail))):
        raise Failure(["path: ambiguous Windows path or alternate data stream refused"])
    return bool(drive)


def clean_path(raw):
    """Absolute, unambiguous path text; symlinks are checked later, never resolved. One leading
    ./ (or .\\ on Windows) is accepted and dropped; any other '.' or '..' component is refused."""
    nt = os.name == "nt"
    if raw and re.match(r"\.[\\/](?![\\/])" if nt else r"\./(?!/)", raw):
        raw = raw[2:]
    if not raw or has_control(raw):
        raise Failure(["path: empty or contains control characters"])
    if any(p in (".", "..") for p in re.split(r"[\\/]" if nt else "/", raw)):
        raise Failure(["path: '.' and '..' components are ambiguous and refused"])
    if nt:
        windows_path(raw)
        return os.path.abspath(raw)
    return raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw)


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


def write_backup(directory, data, name, reader=None):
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


def install(directory, target, new, old, info, first_missing, name, reader=None, new_mode=0o644,
            *, create_only=False, preserve_mode=True):
    """Writes the file atomically; returns (backup path or None, created dir count)."""
    if create_only and (old is not None or info is not None):
        raise Failure(["refusing to replace an existing file"])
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
                os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode) if info and preserve_mode else new_mode)
            os.fsync(handle.fileno())
        if check_chain(directory) is not None:
            raise Failure(["rules directory vanished during install"])
        _, now_info = inspect(target)
        if (now_info is None) != (info is None) or (
            info and (now_info.st_dev, now_info.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise Failure(["target changed during install; nothing replaced"])
        if create_only:
            # Publish the complete file only if the target name is still unused.
            # Do not fall back to replace on filesystems without hard links.
            os.link(tmp, target)
        else:
            os.replace(tmp, target)
            tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return backup, created
