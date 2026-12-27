"""Codex first-install planning, snapshot checks and explicit per-file writes. No UI."""

from dataclasses import dataclass
import datetime as dt
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import re

import _common as C
import generate_codex as G
import install_codex as I
from codex_rule_check import Comparison, DOCUMENT_SAMPLES, SHELL_WRITE, compare, snapshot

PREFIXES = {
    **C.BUILTIN_PREFIXES,
    "git_commit": (("git", "commit"),),
    "dependencies": (("npm", "install"), ("npm", "ci"), ("pip", "install"), ("pip3", "install"),
                     ("python", "-m", "pip", "install"), ("python3", "-m", "pip", "install")),
    "probe": (("echo", "APK_ASK"),),
}
CATEGORIES = (*C.BUILTIN, "git_commit", "dependencies", "probe")
DEFAULTS = {key: "ask" if key in C.BUILTIN else "inherit" for key in CATEGORIES}
PILOT = dict.fromkeys(CATEGORIES, "ask")
GUARDED = dict(DEFAULTS, delete_non_temp="deny", git_push="deny")


def policy(scope, choices, extra):
    """Build a compact normal-mode starter policy, translated by the existing adapter."""
    if set(choices) != set(CATEGORIES) or any(v not in ("ask", "deny", "inherit") for v in choices.values()):
        raise C.Failure(["Invalid starter choices."])
    categories = {key: PREFIXES.get(key, ()) for key, value in choices.items() if value != "inherit"}
    denied = [key for key, value in choices.items() if value == "deny"]
    accepted = []
    for number, (prefix, action) in enumerate(extra.items(), 1):
        if action not in ("ask", "deny") or not isinstance(prefix, tuple) or validate_prefix(prefix, accepted):
            raise C.Failure(["Invalid or overlapping custom prefix."])
        accepted.append(prefix)
        key = f"custom_{number}"
        categories[key] = (prefix,)
        if action == "deny":
            denied.append(key)
    lines = ['mode = "normal"']
    if scope.kind == "project":
        lines.append('workspaces = ["."]')
    else:
        lines += ['# Replace ~/project with your project path before syncing or configuring the sandbox.',
                  'workspaces = ["~/project"]']
    lines += ['sync_targets = ["codex"]', '', '[network]', 'mode = "unrestricted"', '', '[learning]', 'enabled = false']
    if denied:
        commands = [p for key in denied for p in categories[key]]
        lines += ['', '[always_deny]', f'categories = {json.dumps(denied)}',
                  f'command_prefixes = {json.dumps(commands)}']
    for key, commands in categories.items():
        lines += ['', f'[dangerous_categories.{key}]']
        if key not in C.BUILTIN:
            lines.append(f'matchers.command_prefixes = {json.dumps(commands)}')
    return "\n".join(lines) + "\n"


def translate(raw, root):
    data = C.load_toml(raw)
    G.autonomy_table(data)
    return G.translate(C.parse(data, str(root)), dt.datetime.now(dt.timezone.utc))


def targets(root):
    return root / C.DEFAULT_CONFIG, root / ".codex" / "rules" / G.RULES_NAME


def current(path):
    if C.check_chain(str(path.parent)) is not None:
        return None
    return C.inspect(path)[0]


CONTROL = ("echo", "APK_CONTROL")
PROBE = ("echo", "APK_ASK")


def validate_prefix(tokens, extras):
    """Validate simple words and reject overlap, including either direction of a prefix."""
    if not tokens or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", t) for t in tokens):
        return "syntax"
    known = [p for group in PREFIXES.values() for p in group] + list(extras) + [CONTROL]
    if any(tokens[:len(p)] == p or p[:len(tokens)] == tokens for p in known):
        return "overlap"
    return None


@dataclass(frozen=True)
class Scope:
    kind: str
    project: Path | None
    config: Path
    rules: Path
    layers: tuple  # (kind, directory) pairs. None means discovery was inconclusive.


def user_home():
    value = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    if not os.path.isabs(value):
        raise C.Failure(["User scope needs an absolute Codex home."])
    return Path(C.clean_path(value))


def workspace_parent(root):
    """Use the nearest marked enclosing workspace, never scan sibling repositories."""
    stops = {Path(s) for s in os.environ.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep) if s}
    stops.add(Path(os.path.expanduser("~")))
    for parent in root.parents:
        if parent in stops or parent == parent.parent:
            break
        for marker in (".codex", "AGENTS.md", ".git"):
            try:
                (parent / marker).lstat()
            except FileNotFoundError:
                continue
            return parent
    return None


def same_directory(first, second):
    if first == second:
        return True
    try:
        return first.samefile(second)
    except OSError:
        return False  # missing or unreadable layers are checked independently


def resolve_scope(kind, project=None, workspace=None, *, user_only=False):
    if kind not in ("project", "user"):
        raise C.Failure(["Unknown scope."])
    if "GIT_DIR" in os.environ or "GIT_WORK_TREE" in os.environ:
        raise C.Failure(["Unset GIT_DIR and GIT_WORK_TREE before selecting a project."])
    if user_only and (kind != "user" or project is not None or workspace is not None):
        raise C.Failure(["User-only preview cannot include a project or workspace."])
    if project == "" or workspace == "":
        raise C.Failure(["Empty project or workspace path."])
    start = Path(project or ".").resolve(strict=True)
    try:
        root = Path(C.clean_path(C.git_toplevel(start)))
    except C.Failure:
        if kind == "project" or project is not None:
            raise
        root = None  # user-only setup also works outside Git
    if root is not None and not start.is_relative_to(root):
        raise C.Failure(["Unexpected Git root."])
    try:
        home = user_home()
    except C.Failure:
        if kind == "user":
            raise
        home = None
    if home and root and (same_directory(home, root) or same_directory(home, root / ".codex")):
        raise C.Failure(["Codex home collides with this project's targets. Check CODEX_HOME."])
    if user_only:
        root = None  # still check for a target collision, but never simulate the kit's project layers
    layers = [("user", home / "rules" if home else None)]
    try:
        if workspace:
            parent = Path(workspace).resolve(strict=True)
            if not parent.is_dir() or (root and not root.is_relative_to(parent)):
                raise C.Failure(["Workspace must be a directory containing the selected project."])
        else:
            parent = workspace_parent(root) if root else None
    except PermissionError:
        layers.append(("workspace", None))
        parent = None
    if parent and parent != root and not (home and same_directory(home, parent / ".codex")):
        layers.append(("workspace", parent / ".codex" / "rules"))
    if root:
        layers.append(("project", targets(root)[1].parent))
    if kind == "user":
        config, rules = home / C.DEFAULT_CONFIG, home / "rules" / G.RULES_NAME
    else:
        config, rules = targets(root)
    return Scope(kind, root, config, rules, tuple(layers))


class State(str, Enum):
    GENERATED = "Generated"
    INSTALLED = "Installed"
    VERIFIED = "Verified"
    UNKNOWN = "Unknown"


@dataclass(frozen=True)
class Status:
    state: State
    generated: int
    installed: int
    verified: int = 0

    @classmethod
    def on_disk(cls, decisions):
        return cls(State.INSTALLED, len(decisions), len(decisions))

    @property
    def unknown(self):
        return self.generated - self.verified


@dataclass(frozen=True)
class Plan:
    scope: Scope
    files: tuple
    decisions: dict
    comparison: Comparison

    @property
    def review_id(self):
        """Detect drift between a chat preview and its recheck. Never proof of approval."""
        files = [(item.target, item.state, hashlib.sha256(item.new).hexdigest()) for item in self.files]
        return hashlib.sha256(repr((self.scope, files, self.comparison)).encode("utf-8")).hexdigest()

    @property
    def complete(self):
        return all(item.old == item.new for item in self.files)

    @property
    def status(self):
        rules = self.files[1]
        if rules.old == rules.new:
            return Status.on_disk(self.decisions)
        return Status(State.GENERATED, len(self.decisions), 0)


def preview(scope, choices, extra):
    text = policy(scope, choices, extra)
    generated = translate(text.encode(), scope.config.parent)
    files = []
    for path, content in ((scope.config, text), (scope.rules, generated.rules)):
        if len(content.encode()) > C.MAX_RULES:
            raise C.Failure(["Draft too large."])
        item = I.prepare(str(path.parent), path.name, content, C.check_chain(str(path.parent)))
        if item.state == "differs":
            raise C.Failure([f"{path.name} differs. Keep it and use the advanced workflow."])
        files.append(item)
    diagnostics = DOCUMENT_SAMPLES if os.name == "posix" else ()
    samples = tuple(dict.fromkeys([*generated.decisions, ("git", "status"), CONTROL, *diagnostics]))
    comparison = compare(scope.layers, scope.rules, files[1].new, samples)
    return Plan(scope, tuple(files), generated.decisions, comparison)


def verify(scope, plan=None):
    """Only disk evidence. A regenerated rule match cannot establish a live decision."""
    raw, native = current(scope.config), current(scope.rules)
    if plan and (raw, native) != tuple(item.new for item in plan.files):
        raise C.Failure(["Files no longer match the preview."])
    if raw is None or native is None:
        raise C.Failure(["Missing policy or rules. Check the preview."])
    result = translate(raw, scope.config.parent)
    if native != result.rules.encode():
        raise C.Failure(["Rules are out of sync with policy."])
    return result.decisions


def runtime_status(decisions, *, fresh=False, control=None, probe=None):
    """Count only the exact, owner-observed probe. Never infer other prefixes or its source layer."""
    count = len(decisions)
    expected = {"prompt": "native_prompt", "forbidden": "native_block"}.get(decisions.get(PROBE))
    if fresh and control == "direct" and expected and probe == expected:
        return Status(State.VERIFIED, count, count, 1)
    return Status(State.UNKNOWN, count, count)


def create_approved(plan, index):
    """Call only for the specific file the owner just approved. Never replace an existing file."""
    config, rules = plan.files
    if index not in (0, 1) or plan.files[index].old is not None:
        raise C.Failure(["Not a new installation target."])
    item = plan.files[index]
    expected = (config.new if index == 1 else config.old, rules.old)
    if (current(plan.scope.config), current(plan.scope.rules)) != expected:
        raise C.Failure(["Files changed. Preview again."])
    if snapshot(plan.scope.layers).fingerprint != plan.comparison.fingerprint:
        raise C.Failure(["Rule layers changed. Preview again."])
    target = Path(item.target)
    directory = str(target.parent)
    I.install(directory, item.target, item.new, None, None, C.check_chain(directory),
              name=item.name, new_mode=0o600, create_only=True)
    if current(target) != item.new:
        raise C.Failure(["Readback failed for " + item.name])
