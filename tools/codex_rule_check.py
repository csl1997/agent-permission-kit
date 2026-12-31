"""Read-only, sample-based Codex rule comparison. Never run a sample command."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import _common as C
from task_scratch import ScratchChanged, TaskScratch

UNKNOWN = "Unknown"
UNMATCHED = "unmatched"
# Only argv to execpolicy check, never a shell invocation.
SHELL_WRITE = ("/bin/bash", "-c", "cat > README.md <<'DOC'\nexample\nDOC")
DOCUMENT_SAMPLES = (("cat", "README.md"), SHELL_WRITE)


@dataclass(frozen=True)
class Snapshot:
    files: dict
    errors: tuple

    @property
    def fingerprint(self):
        return (tuple((path, hashlib.sha256(data).digest()) for path, data in self.files.items()),
                self.errors)


def snapshot(layers):
    """Read candidate layers, keeping unsafe files and diagnostic text out of the UI."""
    files, errors = {}, []
    for name, directory in layers:
        if directory is None:
            errors.append((name, "unresolved"))
            continue
        try:
            if C.check_chain(str(directory)) is not None:
                continue
            paths = sorted(directory.iterdir())
        except (OSError, C.Failure):
            errors.append((name, "unreadable"))
            continue
        for path in paths:
            if not path.name.endswith(".rules"):
                continue
            try:
                data, _ = C.inspect(path)
                if data is None:
                    raise FileNotFoundError
                files[path] = data
            except (OSError, C.Failure):
                if (name, "unreadable") not in errors:
                    errors.append((name, "unreadable"))
    return Snapshot(files, tuple(errors))


@dataclass(frozen=True)
class Row:
    command: tuple
    before: str
    after: str
    restricting: tuple = ()
    kit: str | None = None
    without: str | None = None  # review only, omit just the selected kit file


@dataclass(frozen=True)
class View:
    layers: tuple
    rows: tuple
    errors: tuple


@dataclass(frozen=True)
class Comparison:
    fingerprint: tuple
    views: tuple


def decision(binary, paths, command, directory, env, deadline):
    if not paths:
        return UNMATCHED
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    args = [binary, "execpolicy", "check"]
    if command == SHELL_WRITE:
        args.append("--resolve-host-executables")
    for path in paths:
        args.extend(("--rules", str(path)))
    proc = subprocess.run([*args, "--", *command], cwd=directory, env=env, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=min(3, remaining), check=True)
    result = json.loads(proc.stdout)
    if isinstance(result, dict):
        if result.get("decision") in ("allow", "prompt", "forbidden"):
            return result["decision"]
        if result.get("matchedRules") == [] and result.get("decision") is None:
            return UNMATCHED
    raise ValueError("unexpected check result")


def sample_rows(binary, before, after, samples, deadline, cache, layers, candidate, omitted):
    """Use a fresh, flat directory per view. Never recursively clean subprocess output."""
    with TaskScratch(Path(tempfile.gettempdir()).resolve()) as artifacts:
        directory = artifacts.path
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT") if k in os.environ}
        env.update(HOME=str(directory), USERPROFILE=str(directory), CODEX_HOME=str(directory),
                   TMPDIR=str(directory), TEMP=str(directory), TMP=str(directory),
                   GIT_CEILING_DIRECTORIES=str(directory.parent))
        copies = {}

        def check(inputs, command):
            key = (inputs, command)
            if key not in cache:
                for data in inputs:
                    if data not in copies:
                        copies[data] = artifacts.write_disposable(data)
                paths = [copies[data] for data in inputs]
                cache[key] = decision(binary, paths, command, directory, env, deadline)
            return cache[key]

        for command in samples:
            old, new = check(before, command), check(after, command)
            # A shorter custom prefix can match a diagnostic without being an exact argv key.
            kit = check((candidate,), command) if omitted is None and command in DOCUMENT_SAMPLES else None
            without = check(omitted, command) if omitted is not None else None
            restricting = ()
            if (omitted is not None or command == SHELL_WRITE) and old in ("prompt", "forbidden"):
                # Show only layers independently reproducing the pre-existing restriction.
                restricting = tuple(name for name, files in layers if files and check(files, command) == old)
            yield Row(command, old, new, restricting, kit, without)


def compare(layers, target, candidate, samples, *, review_snapshot=None):
    """Compare immutable input copies, optionally showing the user baseline separately."""
    review = review_snapshot is not None
    source = review_snapshot if review else snapshot(layers)
    binary = shutil.which("codex", path=os.environ.get("PATH", ""))
    groups = [layers]
    if len(layers) > 1 and layers[0][1] == target.parent:
        groups.insert(0, layers[:1])
    deadline = time.monotonic() + 30
    cache = {}
    views = []
    for group in groups:
        names = tuple(name for name, _ in group)
        dirs = {directory for _, directory in group}
        issues = [(name, reason) for name, reason in source.errors if name in names]
        if not binary:
            issues.append(("codex", "missing"))
        rows = []
        if not issues:
            before = {p: data for p, data in source.files.items() if p.parent in dirs}
            after = before if candidate is None else {**before, target: candidate}
            omitted = tuple(data for p, data in before.items() if p != target) if review else None
            individual = [(name, tuple(data for p, data in before.items() if p.parent == directory))
                          for name, directory in group]
            try:
                rows.extend(sample_rows(os.path.abspath(binary), tuple(before.values()), tuple(after.values()),
                                        samples, deadline, cache, individual, candidate, omitted))
            except (subprocess.TimeoutExpired, TimeoutError):
                issues.append(("codex", "timeout"))
            except ScratchChanged:
                rows.clear()
                cache.clear()
                issues.append(("codex", "scratch"))
            except subprocess.CalledProcessError:
                reason = "shell" if len(rows) < len(samples) and samples[len(rows)] == SHELL_WRITE else "failed"
                issues.append(("codex", reason))
            except (OSError, C.Failure, ValueError):
                issues.append(("codex", "failed"))
        rows.extend(Row(command, UNKNOWN, UNKNOWN, without=UNKNOWN if review else None)
                    for command in samples[len(rows):])
        views.append(View(names, tuple(rows), tuple(issues)))
    return Comparison(source.fingerprint, tuple(views))
