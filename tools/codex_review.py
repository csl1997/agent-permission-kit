"""Read-only Codex command review. No samples are executed and no changes are applied."""

from dataclasses import dataclass, replace
import os
from typing import NamedTuple

import _common as C
import codex_rule_check as rules
import codex_setup_core as core
import install_codex as installer

ROUTINE = (("git", "status"), ("git", "add"), ("python3", "-m", "unittest"), ("npm", "test"))
GUARDS = (*core.PREFIXES["delete_non_temp"], *core.PREFIXES["git_push"])


@dataclass(frozen=True)
class Diagnosis:
    interrupted: tuple
    clear: tuple
    guarded: tuple
    unguarded: tuple
    unknown: tuple


def diagnose(rows):
    """Classify current sample decisions in one view. Optional presets stay in the table."""
    interrupted, clear, guarded, unguarded, unknown = [], [], [], [], []
    for row in rows:
        if row.command in ROUTINE or row.command in rules.DOCUMENT_SAMPLES:
            restricted, unrestricted = interrupted, clear
        elif row.command in GUARDS:
            restricted, unrestricted = guarded, unguarded
        else:
            continue
        if row.before in ("prompt", "forbidden"):
            restricted.append(row)
        elif row.before in ("allow", rules.UNMATCHED):
            unrestricted.append(row)
        else:
            unknown.append(row)
    return Diagnosis(tuple(interrupted), tuple(clear), tuple(guarded), tuple(unguarded), tuple(unknown))


def routes(decision):
    """Possible reviewers under interactive approval policies, never a claim about a live decision."""
    if decision == "prompt":
        return "user_review", "auto_review"
    result = {"forbidden": "blocked", "unmatched": "platform", "allow": "outside_sandbox"}.get(decision, "unknown")
    return result, result


def exposes_allow(row):
    """Removal and a preset switch can have different effects."""
    if row.before not in ("prompt", "forbidden"):
        return ()
    return tuple(name for name, decision in (("without", row.without), ("guarded", row.after))
                 if decision == "allow")


class Summary(NamedTuple):
    current_prompts: int
    retained_prompts: int
    newly_blocked: int
    unmasked_allows: int
    unknown: int


def summary(rows):
    """Counts of fixed examples in one view, never live request or dialog counts."""
    return Summary(
        sum(r.before == "prompt" for r in rows),
        sum(r.before == r.without == "prompt" for r in rows),
        sum(r.before in ("prompt", "unmatched", "allow") and r.after == "forbidden" for r in rows),
        sum(bool(exposes_allow(r)) for r in rows),
        sum(rules.UNKNOWN in (r.before, r.without, r.after) for r in rows),
    )


@dataclass(frozen=True)
class Review:
    scope: core.Scope
    views: tuple
    diffs: tuple
    refused: bool
    present: bool | None
    rules_only: bool


def _pair(scope, preset):
    config = core.policy(scope, preset, {}).encode()
    return config, core.translate(config, scope.config.parent).rules.encode()


def _guarded_preview(scope, source):
    # Only print generated, known bytes. Do not parse or expose personal policy content.
    if any(name == scope.kind for name, _ in source.errors):
        return None, (), False
    try:
        old = core.current(scope.config), source.files.get(scope.rules)
    except (C.Failure, OSError):
        return None, (), False
    new = _pair(scope, core.GUARDED)
    known = (new, _pair(scope, core.PILOT), _pair(scope, core.DEFAULTS))
    # An earlier native-only install can have its generating policy elsewhere.
    # Compare known rule bytes alone. Never search for or invent its policy.
    rules_only = old[0] is None and any(old[1] == pair[1] for pair in known)
    if not rules_only and old != (None, None) and old not in known:
        return None, (), False
    diffs = tuple(installer.diff_text(a, b, str(path)) for path, a, b in
                  zip((scope.config, scope.rules), old, new) if a != b and not (rules_only and path == scope.config))
    return new[1], diffs, rules_only


def samples():
    # Cover every prefix affected by a starter preset switch, plus ordinary work.
    commands = list(ROUTINE)
    commands.extend(prefix for group in core.PREFIXES.values() for prefix in group)
    if os.name == "posix":
        commands.extend(rules.DOCUMENT_SAMPLES)
    return tuple(dict.fromkeys(commands))


def inspect(scope, *, guarded=False, prefer_installed=False):
    source = rules.snapshot(scope.layers)
    # An unscoped check can find a user-only install without a second scan.
    user = dict(scope.layers).get("user")
    if (prefer_installed and not guarded and scope.kind == "project" and not source.errors
            and scope.rules not in source.files and user and user / scope.rules.name in source.files):
        scope = replace(scope, kind="user", rules=user / scope.rules.name, config=user.parent / C.DEFAULT_CONFIG)
    present = None if any(name == scope.kind for name, _ in source.errors) else scope.rules in source.files
    candidate, diffs, rules_only = _guarded_preview(scope, source) if guarded else (None, (), False)
    comparison = rules.compare(scope.layers, scope.rules, candidate, samples(), review_snapshot=source)
    return Review(scope, comparison.views, diffs, guarded and candidate is None, present, rules_only)
