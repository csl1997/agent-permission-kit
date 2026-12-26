"""Opt-in Codex PermissionRequest hook. Preview only unless invoked with --hook.

Never execute the proposed command. Empty output leaves the native flow alone.
Requires POSIX, a trusted Git checkout and a private area without concurrent writers.
"""

import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402

MAX_ENTRIES, MAX_DEPTH, SECONDS = 256, 8, 2
PRIVILEGED = {"sandbox_permissions", "justification", "prefix_rule", "additional_permissions",
              "permissions", "require_escalated", "escalated", "bypass_permissions", "bypassPermissions"}
PROTECTED = {"agents.md", "claude.md", "gemini.md", "skill.md", "rules", "hooks", "config",
             "skills", "agents", "policy", "policy.md", "settings", "codex", "rule_block.md", C.DEFAULT_CONFIG}
SOURCES = {Path(__file__).resolve(), Path(C.__file__).resolve()}
ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def require(ok):
    if not ok:
        raise ValueError


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def request(raw):
    require(len(raw) <= 65536)
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(data["hook_event_name"] == "PermissionRequest" and data["tool_name"] == "Bash")
    require(not PRIVILEGED.intersection(data) and not data.get("tool_target_is_remote") and not data.get("review_only"))
    require(data.get("permission_mode", "default") in ("default", "on-request"))
    cwd = Path.cwd()
    tool = data["tool_input"]
    require(tool.keys() <= {"command", "description", "timeout", "workdir"})
    require(tool.get("description") is None or isinstance(tool["description"], str))
    workdirs = (data.get("workdir"), tool.get("workdir"))
    for value in (data["cwd"], *(v for v in workdirs if v is not None)):
        require(Path(value).is_absolute() and Path(value).resolve(strict=True) == cwd)
    cmd = tool["command"]
    require(len(cmd) <= 8192 and re.fullmatch(r"[a-zA-Z0-9_./ -]+", cmd))
    name, *args = cmd.split()
    require(args and name in ("rm", "rmdir", "unlink"))
    recursive = False
    while name == "rm" and args and args[0] in ("-r", "-f", "-rf", "-fr"):
        recursive |= "r" in args.pop(0)
    if args[:1] == ["--"]:
        args.pop(0)
    require(0 < len(args) <= 32 and (name != "unlink" or len(args) == 1))
    require(all(not a.startswith("-") and "//" not in a for a in args))
    return name, recursive, [(Path(C.clean_path(a)), a.endswith("/")) for a in args]


def safe_parts(parts):
    for part in parts:
        require(part == ".apk-tmp" or re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part))
        key = part.lower()
        require(key not in PROTECTED and not key.endswith((".rules", ".toml", ".ini", ".cfg")))
        require(not key.startswith(("config.", "settings.", "hooks.", "rules.", "agents.", "agent-permission.")))


def protected_path(parts, pattern):
    """Match a path or a protected parent, with ** spanning zero or more components."""
    if not pattern:
        return True
    if pattern[0] == "**":
        return any(protected_path(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatch.fnmatchcase(parts[0], pattern[0]) and protected_path(parts[1:], pattern[1:])


def policy(path, name):
    require(path.name == C.DEFAULT_CONFIG and C.check_chain(path.parent) is None)
    raw, info = C.inspect(path, C.MAX_CONFIG)
    require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
    data = C.load_toml(raw)
    cfg = C.parse(data, str(path.parent))
    cwd = Path.cwd()
    roots = (Path(r).expanduser() for r in cfg.roots)
    root = max((r for r in roots if cwd.is_relative_to(r)), key=lambda r: len(r.parts))
    require(root not in (Path("/"), Path.home()) and C.check_chain(root) is None)
    require(not {".git", ".codex", ".claude", ".agents", ".config"}.intersection(p.lower() for p in root.parts))
    protected = set()
    for selectors in (cfg.deny, *cfg.cats.values()):
        require(not any(fnmatch.fnmatchcase("bash", t.casefold()) for t in selectors["tools"]))
        require(not any(p[0] == name for p in selectors["command_prefixes"]))
        for glob in selectors["paths"]:
            candidate = Path(glob).expanduser()
            require(".." not in candidate.parts and not C.has_control(glob))
            protected.add(tuple(part.casefold() for part in candidate.parts))
    require("delete_non_temp" not in cfg.deny["categories"])
    patterns = data["temp_file_patterns"]
    require(isinstance(patterns, list) and 0 < len(patterns) <= 64)
    zones = []
    for pattern in patterns:
        require(len(pattern) <= 256)
        *prefix, leaf = pattern.split("/")
        require(prefix and (leaf == "**" or re.fullmatch(r"\*[.][a-zA-Z0-9_-]+", leaf)))
        safe_parts(prefix)
        zones.append((Path(*prefix), leaf))
    return root, zones, protected


def git(deadline, *args):
    left = deadline - time.monotonic()
    require(left > 0)
    env = dict(PATH=os.defpath, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    if "TMPDIR" in os.environ:
        env["TMPDIR"] = os.environ["TMPDIR"]
    result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                             *args], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            check=True, timeout=left)
    require(not result.stderr)
    return result.stdout


def stamp(path, *, optional=False):
    """A within-request change check, never evidence of who created a file."""
    try:
        s = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    require(not C.is_link(s))
    return s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_ctime_ns, s.st_mtime_ns


def mount_id(path):
    """Linux mount identity for mixed-device regular files. Missing evidence abstains."""
    require(sys.platform == "linux")
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
    try:
        require(not C.is_link(os.fstat(fd)))
        fields = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="ascii").splitlines()
        value, = (line.split(":", 1)[1].strip() for line in fields if line.startswith("mnt_id:"))
        require(value.isdecimal())
        return int(value)
    finally:
        os.close(fd)


def check(raw, config, deadline):
    name, recursive, targets = request(raw)
    watched = {config: stamp(config)}
    root, zones, protected = policy(config, name)
    cwd = Path.cwd()
    require(not {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"} & os.environ.keys())
    top, metadata, *head = git(deadline, "rev-parse", "--show-toplevel", "--absolute-git-dir",
                               "--revs-only", "HEAD").decode().splitlines()
    repo = Path(top)
    require(cwd.is_relative_to(repo) and Path(metadata) == repo / ".git")
    require(C.check_chain(metadata) is None and len(head) <= 1)
    require(not head or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head[0]))
    # A nested checkout must not hide tracking by an enclosing workspace repository.
    if repo != root and repo.is_relative_to(root):
        for parent in repo.parents:
            require(stamp(parent / ".git", optional=True) is None)
            if parent == root:
                break
    index = Path(metadata) / "index"
    lock = Path(metadata) / "index.lock"
    watched[index] = stamp(index, optional=True)
    if watched[index] is None:
        require(not head)
    else:
        require(stat.S_ISREG(watched[index][2]) and watched[index][3] == 1)
    require(stamp(lock, optional=True) is None)
    checked = {}
    entries = 0

    def visit(path, depth):
        nonlocal entries
        entries += 1
        require(depth <= MAX_DEPTH and entries <= MAX_ENTRIES and time.monotonic() < deadline)
        rel = path.relative_to(root)
        safe_parts(rel.parts)
        for pattern in protected:
            parts = path.parts if pattern[0] == "/" else rel.parts
            require(not protected_path(tuple(p.casefold() for p in parts), pattern))
        require(any(zone in rel.parents and (leaf == "**" or
                    (rel.parent == zone and fnmatch.fnmatchcase(rel.name, leaf))) for zone, leaf in zones))
        require(path.is_relative_to(repo) and not cwd.is_relative_to(path))
        require(path not in checked and C.check_chain(path.parent) is None)
        checked[path] = stamp(path)
        dev, _, mode, links, *_ = checked[path]
        require(path.resolve(strict=True) == path)
        # OverlayFS may report a backing device for ordinary files on the same mount.
        if dev != root.stat().st_dev:
            require(stat.S_ISREG(mode) and mount_id(path) == mount_id(root))
        require(path not in SOURCES)
        if stat.S_ISREG(mode):
            require(name != "rmdir" and links == 1)
            return
        require(stat.S_ISDIR(mode) and (recursive or name == "rmdir"))
        with os.scandir(path) as children:
            for child in children:
                require(recursive)
                visit(path / child.name, depth + 1)

    specs = []
    for path, directory_only in targets:
        rel = path.relative_to(repo)
        require(path.is_relative_to(root) and C.check_chain(path.parent) is None)
        for parent in path.parents:
            if parent == repo:
                break
            require(stamp(parent / ".git", optional=True) is None)
            if parent not in watched:
                watched[parent] = stamp(parent)
        visit(path, 0)
        require(not directory_only or stat.S_ISDIR(checked[path][2]))
        specs.append(":(top,icase,literal)" + rel.as_posix())
    # Include staged files and paths removed from the index but still present in HEAD.
    tree = ["--with-tree=" + head[0]] if head else []
    require(not git(deadline, "ls-files", "--cached", "-z", *tree, "--", *specs))
    require(stamp(lock, optional=True) is None)
    for path, before in (watched | checked).items():
        require(C.check_chain(path.parent) is None and stamp(path, optional=True) == before)
    require(time.monotonic() < deadline)


def preview(config):
    command = shlex.join([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                          "--hook", "--config", str(config)])
    hook = {"type": "command", "command": command, "timeout": 4}
    return {"hooks": {"PermissionRequest": [{"matcher": "^Bash$", "hooks": [hook]}]}}


def main():
    try:
        action, option, value = sys.argv[1:]
        require(os.name == "posix" and option == "--config")
        config = Path(C.clean_path(value))
        if action == "--preview":
            print(json.dumps(preview(config), indent=2))
            return
        require(action == "--hook" and os.path.isabs(value))
        signal.signal(signal.SIGALRM, lambda *_: require(False))
        signal.setitimer(signal.ITIMER_REAL, SECONDS)
        check(sys.stdin.buffer.read(65537), config, time.monotonic() + SECONDS)
        signal.setitimer(signal.ITIMER_REAL, 0)
        print(json.dumps(ALLOW))
    except Exception:
        # Includes malformed input, I/O failures, timeouts and indeterminate Git state.
        return


if __name__ == "__main__":
    main()
