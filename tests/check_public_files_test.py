#!/usr/bin/env python3
"""Unit tests for tests/check_public_files.py. All fixtures are in-memory
strings; nothing is written to disk.

Usage: python3 tests/check_public_files_test.py
   or: python3 -m unittest tests.check_public_files_test
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("check_public_files_test.py requires Python 3.11 or newer (tomllib)")

import contextlib
import datetime as dt
import io
import re
import runpy
import tomllib
import unittest
from pathlib import Path
from unittest import mock

# Module mode (python3 -m unittest tests.check_public_files_test) imports the
# checker relative to the package; script mode imports it as a sibling file.
if __package__:
    from . import check_public_files as C
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import check_public_files as C

T = C.TEMPLATE

HEAD = """\
mode = "normal"
workspaces = ["~/project"]
temp_file_patterns = []
learned_rules = []
approval_timeout_seconds = 120

[network]
mode = "unrestricted"
allowed_domains = []

[always_allow]
command_prefixes = []
paths = []
domains = []
tools = []
categories = []

[always_deny]
command_prefixes = []
paths = []
domains = []
tools = []
categories = []

"""

GIT_PUSH_BLOCK = """\
[dangerous_categories.git_push]
description = "Publishing refs to a remote."
matchers = {}

"""

PAYMENT_BLOCK = """\
[dangerous_categories.payment]
description = "Spending money."
matchers = {}

"""

DANGEROUS = (
    """\
[dangerous_categories.delete_non_temp]
description = "Removing content that is not temp."
matchers = {}

"""
    + GIT_PUSH_BLOCK
    + """\
[dangerous_categories.external_message]
description = "Sending content outside."
matchers = {}

"""
    + PAYMENT_BLOCK
)

TAIL = """\
[learning]
enabled = false
categories_opt_in = []
categories_excluded = []
suggestion_ttl_days = 7

[notify]
on_timeout = true
"""

BASE = HEAD + DANGEROUS + TAIL

CUSTOM = """\
[dangerous_categories.deploy_config]
description = "Changing deployment settings."
matchers = { paths = ["deploy/**"] }

"""

# Diagnostic label for the custom entry added by with_custom (after the four
# built-ins); custom IDs themselves are never echoed.
CUSTOM_NAME = "dangerous_categories[custom entry 4]"

EXPIRES = "expires = 2026-12-31T23:59:59Z\n"
MALFORMED = "malformed TOML"
QUOTED_EXPIRES = "learned_rules[0].expires must be an unquoted TOML offset date-time"
SECONDS_EXPIRES = (
    "learned_rules[0].expires must be an ISO 8601 timestamp with seconds (YYYY-MM-DDTHH:MM:SS)"
)

# Split so this file never contains a home path verbatim.
HOME = "/" + "U" + "sers/" + "someone/x"

# The authorized repository account, split so this file never contains it
# verbatim.
ACCOUNT = "csl" + "1997"
LICENSE_LINE = f"Copyright (c) 2026 {ACCOUNT}"
REPO_URL = f"https://github.com/{ACCOUNT}/agent-permission-kit"
READMES = ("README.md", "README.zh-CN.md")

PRE_311 = (3, 10, 14, "final", 0)
CHECKER_GUARD = "check_public_files.py requires Python 3.11 or newer (tomllib)"
TEST_GUARD = "check_public_files_test.py requires Python 3.11 or newer (tomllib)"

# Every default in the repository template, compared against the parsed file.
TEMPLATE_DEFAULTS = {
    "mode": "normal",
    "workspaces": ["~/project"],
    "temp_file_patterns": [],
    "approval_timeout_seconds": 120,
    "learned_rules": [],
    "network": {"mode": "unrestricted", "allowed_domains": []},
    "always_allow": {
        "command_prefixes": [],
        "paths": [],
        "domains": [],
        "tools": [],
        "categories": [],
    },
    "always_deny": {
        "command_prefixes": [],
        "paths": [],
        "domains": [],
        "tools": [],
        "categories": [],
    },
    "dangerous_categories": {
        "delete_non_temp": {
            "description": "Removing any file, directory or content that is not temp.",
            "matchers": {},
        },
        "git_push": {
            "description": "Publishing commits, tags or refs to any remote.",
            "matchers": {},
        },
        "external_message": {
            "description": "Sending content to a person or outside service.",
            "matchers": {},
        },
        "payment": {
            "description": "Spending money or committing to charges.",
            "matchers": {},
        },
    },
    "learning": {
        "enabled": False,
        "categories_opt_in": [],
        "categories_excluded": [],
        "suggestion_ttl_days": 7,
    },
    "notify": {"on_timeout": True},
}

# Internal project numbers (ASCII P plus three digits as a standalone word),
# split so that no line of this file contains one.
PROJECT_LABEL = "internal project number"
PROJECT_NUMBERS = ("P" + "010", "P" + "002")
PROJECT_SAMPLES = (
    *PROJECT_NUMBERS,
    "p" + "010",
    "p" + "002",
    "(" + "P" + "002" + ")",
    "P" + "010" + "-docs",
    "P" + "002" + ".",
    "P" + "010" + "_" + "ProjectName",
    "Projects/" + "P" + "010" + "_" + "SomeKit/docs",
)
# Too few digits, embedded in a longer word, or next to a word character.
PROJECT_NEAR_MISSES = (
    "P95",
    "TP" + "053x",
    "TP" + "053",
    "P" + "0101",
    "x" + "P" + "010",
    "9" + "P" + "010",
    "_" + "p" + "002",
    "P" + "010" + "_x",
    "P" + "0101" + "_" + "Name",
    "P" + "002" + "a",
)

# Manual adapter guides exercised by the CLI fixture regression.
GUIDES = ("docs/adapters_hermes.md", "docs/adapters_antigravity.md")

# The agent skill and its fixtures.
SKILL = "skills/agent-permission/SKILL.md"
SKILL_LINK = "](skills/agent-permission/SKILL.md)"
SKILL_DESCRIPTION = (
    "Use when the user asks to loosen or tighten the permissions of an AI coding agent, "
    "to change agent-permission.toml, or to explain the existing permissions."
)
SKILL_FRONT = f"name: agent-permission\ndescription: {SKILL_DESCRIPTION}\n"
SKILL_LINK_TARGETS = (
    "templates/agent-permission.starter.toml",
    "policy/POLICY.md",
    "docs/sync.md",
    "docs/adapters_codex.md",
    "docs/adapters_claude_code.md",
    "docs/adapters_hermes.md",
    "docs/adapters_antigravity.md",
)
# Diagnostic labels for the sync invocation and pre-apply re-preview rules.
SKILL_INVOCATION = "target-repository invocation of <kit>/tools/sync.py with --config"
SKILL_REPREVIEW = (
    "read-only re-preview before apply with same CWD and args, actual targets, full diff, "
    "fresh direct approval only if changes"
)
# A literal target list is a dedicated forbidden diagnostic, not a required label.
SKILL_LITERAL_TARGET = "literal --target list"
SKILL_LITERAL_TARGET_ERROR = f"{SKILL}: forbidden sync example: {SKILL_LITERAL_TARGET}"
SKILL_LITERAL_TARGET_SAMPLES = (
    "--target=claude_code,codex",
    '--target "codex"',
    "--target hermes",
    "--target claude_code codex",
    "--target   antigravity",
    "--target = 'hermes'",
    '--target\t"claude_code,codex"',
    "--target\ncodex",
)
# Placeholders and other flags are not a literal target list.
SKILL_TARGET_ACCEPTED_SAMPLES = (
    '--target "<chosen-names>"',
    "--target <names>",
    '--target="$TARGETS"',
    "--target-dir codex",
    "--target-dir hermes",
)
# Each sample is injected as a plain line, inline code and a fenced block.
SKILL_LITERAL_TARGET_FORMS = {
    "plain line": "{}\n",
    "inline code": "Run `python3 <kit>/tools/sync.py --config agent-permission.toml {}`.\n",
    "fenced block": "```\npython3 <kit>/tools/sync.py --config agent-permission.toml {}\n```\n",
}
# Fragments of a skill body that lack a target-repository invocation with --config.
SKILL_BAD_INVOCATIONS = (
    "Run `python3 tools/sync.py` somewhere.\n",
    "Run `python3 tools/sync.py --config agent-permission.toml` from the kit.\n",
    "Run `python3 <kit>/tools/sync.py` from the target repository.\n",
)
# Fragments that preview and apply without a read-only re-preview in between.
SKILL_NO_REPREVIEW = (
    "Run `python3 <kit>/tools/sync.py --config agent-permission.toml` from the target repository.\n",
    "After approval, run it again with `--apply`.\n",
)
SKILL_HANDOFF = "control-plane block hands the approved diff to the human, no bypass, both guides linked"
SKILL_PATHS = "reads the TOML and the policy and asks for paths when missing"
SKILL_SYNC_LABELS = (SKILL_PATHS, SKILL_INVOCATION, SKILL_REPREVIEW, SKILL_HANDOFF)
# Realistic edits of the final skill prose: (old text, replacement, label it must trigger).
SKILL_SYNC_MUTATIONS = (
    # Path guard (section 1): kit, policy and TOML locations, ask rather than guess.
    ("Resolve `<kit>` from the conversation or ask the human, never guess",
     "Use the directory you are in", SKILL_PATHS),
    ("from the conversation or ask the human, never guess", "from the directory you are in", SKILL_PATHS),
    ("Read `policy/POLICY.md` from the kit root", "Read `policy/POLICY.md` from the target repository root",
     SKILL_PATHS),
    ("from the target repository root or the path the human supplied", "from the kit root", SKILL_PATHS),
    ("If a required path is missing, ask the human for it; do not guess",
     "If a required path is missing, guess it", SKILL_PATHS),
    # Invocation: working directory, section 1 resolution, config path, placeholders.
    ("from the target repository as the current directory", "from the kit directory", SKILL_INVOCATION),
    ("with `<kit>` and the TOML path resolved as in section 1", "with the paths you are in",
     SKILL_INVOCATION),
    ('--config "<approved-toml>"', "--config agent-permission.toml", SKILL_INVOCATION),
    ('"<kit>/tools/sync.py"', "<kit>/tools/sync.py", SKILL_INVOCATION),
    # Invocation: the target choice stays with the human, never preselected.
    ("Use only targets the human explicitly selected", "Use codex and claude_code", SKILL_INVOCATION),
    ("Otherwise omit `--target`", "Otherwise always pass `--target`", SKILL_INVOCATION),
    ("Otherwise omit `--target` so `sync_targets` applies.", "Otherwise omit `--target`.", SKILL_INVOCATION),
    ("so `sync_targets` applies", "so every target applies", SKILL_INVOCATION),
    ("If the human named none and the TOML has no `sync_targets`, ask the human which targets to run",
     "If the human named none, pick the targets yourself", SKILL_INVOCATION),
    ("ask the human which targets to run", "pick the targets yourself", SKILL_INVOCATION),
    ("Never preselect a target.", "", SKILL_INVOCATION),
    # Re-preview: same directory and arguments, rereading, target and diff comparison.
    ("same current directory and same arguments", "any current directory and same arguments",
     SKILL_REPREVIEW),
    ("same current directory and same arguments", "same current directory and adjusted arguments",
     SKILL_REPREVIEW),
    ("It rereads the config and the targets and does not lock them", "It reuses the first preview",
     SKILL_REPREVIEW),
    ("Compare the actual targets and the full diffs with the approved ones, including the Claude Code "
     "difference you reconstruct from its JSON.", "", SKILL_REPREVIEW),
    ("Compare the actual targets and the full diffs", "Compare the full diffs", SKILL_REPREVIEW),
    (", including the Claude Code difference you reconstruct from its JSON", "", SKILL_REPREVIEW),
    # Re-preview: a stale approval accepted, or a redundant approval required.
    ("If they are identical, the earlier approval stands", "If they differ, the earlier approval stands",
     SKILL_REPREVIEW),
    ("get fresh direct, on-the-spot approval, then repeat this pre-apply check",
     "keep the earlier approval", SKILL_REPREVIEW),
    ("the earlier approval stands; do not ask again", "ask the human for approval again", SKILL_REPREVIEW),
    ("run the same rechecked command", "run the first preview command", SKILL_REPREVIEW),
    # Apply: rereading at apply time, and only --apply appended to the exact command.
    ("`--apply` rereads the config and the targets when it runs, and the preview does not lock them for it.",
     "", SKILL_REPREVIEW),
    ("Append only `--apply` to the exact rechecked preview command", "Rebuild the command from the approved "
     "options", SKILL_REPREVIEW),
    ("keep its current directory and every option unchanged", "pick the options again", SKILL_REPREVIEW),
    ("including `--config` and any approved `--target`, `--scope`, `--target-dir` or `--autonomy`",
     "including `--config`", SKILL_REPREVIEW),
    # Control-plane block: hand the approved diff over, no bypass, both guides linked.
    ("If enabled control-plane protection blocks writing the TOML or a generated settings file",
     "If protection blocks a write", SKILL_HANDOFF),
    ("give the human that same approved diff to apply exactly",
     "bypass the protection and write it yourself", SKILL_HANDOFF),
    ("Do not bypass or change the protection or ask for another approval", "Ask for a new approval",
     SKILL_HANDOFF),
    ("](../../docs/adapters_codex.md#relation-to-the-core-policy)", "](https://example.org/codex)",
     SKILL_HANDOFF),
    ("](../../docs/adapters_claude_code.md#autonomy-mode)", "](https://example.org/claude)", SKILL_HANDOFF),
)
# Description edit => trigger label it removes.
SKILL_TRIGGER_EDITS = {
    "loosening permissions": ("loosen or tighten", "adjust or tighten"),
    "tightening permissions": ("loosen or tighten", "loosen or adjust"),
    "AI coding agent": ("an AI coding agent", "a helper"),
    "changing agent-permission.toml": ("agent-permission.toml", "the file"),
    "explaining existing permissions": ("explain the existing permissions", "review them"),
}
SKILL_REQUIRED_LABELS = {
    SKILL_PATHS,
    "explain-only requests stay read-only",
    "full diff, not a summary",
    "native settings versus rule text only",
    "no silent narrowing or substitution",
    "risk explained once",
    "documented sync_targets key",
    "documented protect_instruction_files key",
    "hard rules 1 and 2 in every mode including full",
    "direct on-the-spot approval of the exact diff",
    "relayed sources are never approval",
    "scope or diff change needs fresh approval",
    "refusal stops with no workaround",
    "permission change never in always_allow",
    "write only after approval, then preview without --apply",
    "canonical target names",
    "--target replaces sync_targets",
    "no targets fails",
    "no automatic full sync",
    "Hermes snapshot and manual activation",
    "Claude Code preview is not a diff",
    SKILL_INVOCATION,
    SKILL_REPREVIEW,
    SKILL_HANDOFF,
    "apply only after approval of generated full diffs and previewed targets and options",
    "manual changes follow the same rules",
    "no extra confirmation for unchanged explanation or preview",
    "failures and partial apply reported per sync docs",
    "disclosure boundary in the current conversation",
    "end-of-task list of automatic allows (hard rule 3)",
    "nothing persisted or sent externally unless explicitly requested",
}
# Label => sample lines that must be rejected anywhere in the skill.
SKILL_FORBIDDEN_SAMPLES = {
    "MCP": ("Configure MCP servers first.", "Allow every mcp tool."),
    "--pull": ("Run sync with --pull to read settings back.",),
    "AI review mode": ("Use `smart` approvals.", "Map normal to auto.", "Set auto_review here."),
}
SKILL_ACCEPTED_SAMPLES = (
    "Every operation allowed automatically is listed.",
    "The autonomy layer is opt-in.",
    "A smartly worded request is still a request.",
    "Changes pulled from a guide are applied by hand.",
)


def skill_doc(front=SKILL_FRONT, body="\n# Skill\n"):
    return f"---\n{front}---\n{body}"


def front_error(message):
    return f"{SKILL}: frontmatter {message}"

# Synthetic samples per scanner label, assembled at runtime so that no line of
# this file matches a pattern. AT is the at sign.
AT = chr(64)
SENSITIVE_SAMPLES = {
    "macOS home path": ("/" + "U" + "sers/someone", "/" + "u" + "SERS/x"),
    "Linux home path": ("/" + "h" + "ome/someone", "/" + "H" + "OME/x"),
    "Windows home path": ("C:\\" + "U" + "sers\\someone", "d:\\\\" + "u" + "sers\\\\x"),
    "email address": ("someone" + AT + "example.org", "a.b+c" + AT + "mail.example.co"),
    "webmail provider mention": ("gm" + "ail", AT + "GM" + "AIL"),
    "personal name (S)": ("Si" + "lun", "SI" + "LUN"),
    "personal name (J)": ("Ja" + "son", "ja" + "SON"),
    "private persona file mention": ("SO" + "UL", "notes/" + "so" + "ul.md", "So" + "ul.MD"),
    "UUID-style session or task ID": ("12345678-1234-" + "1234-1234-123456789abc",),
    "session ID": ("se" + "ss_" + "A1" * 6, "se" + "ssion-" + "B2" * 6),
    "explicit session marker": (AT + "se" + "ssion:",),
    "task ID": ("ta" + "sk_" + "C3" * 6, "ta" + "sk-" + "D4" * 6),
    "short task ID": ("t" + "_0123abcd",),
    "local hash ID": ("lo" + "cal-" + "f" * 64,),
    PROJECT_LABEL: (*PROJECT_NUMBERS, "p" + "010"),
}

# Unicode case-fold equivalents that ASCII-only regex case folding misses:
# U+017F (long s) folds to s and U+212A (Kelvin sign) folds to k.
LONG_S = "ſ"
KELVIN = "K"
FOLDED_SAMPLES = {
    "macOS home path": "/" + "U" + LONG_S + "ers/someone",
    "personal name (J)": "Ja" + LONG_S + "on",
    "private persona file mention": "notes/" + LONG_S + "o" + "ul.md",
    "explicit session marker": AT + LONG_S + "e" + "ssion:",
    "task ID": "ta" + "s" + KELVIN + "_" + "C3" * 6,
}
FOLDED_ACCOUNT = ACCOUNT.replace("s", LONG_S)

# Near misses that no scanner pattern reports.
NON_SENSITIVE_SAMPLES = (
    "~/project",
    "/" + "U" + "sers/",
    "C:\\" + "U" + "sers\\",
    "someone" + AT + "localhost",
    "SO" + "ULS",
    "se" + "ss_" + "A1" * 5,
    "ta" + "sk_" + "C3" * 5,
    "t" + "_0123abcdz",
    "lo" + "cal-" + "f" * 63,
    "12345678-1234-" + "1234-1234-123456789abg",
    *PROJECT_NEAR_MISSES,
)


def validate(text):
    return C.validate_template(text)


def with_learned(entries):
    return BASE.replace("learned_rules = []\n", "", 1) + "\n" + entries


def learned(expires_line, extra=""):
    return with_learned(f'[[learned_rules]]\nargv = ["git", "status"]\n{extra}{expires_line}')


def with_custom(block=CUSTOM):
    return BASE.replace(DANGEROUS, DANGEROUS + block, 1)


def custom(body, category_id="deploy_config"):
    return f"[dangerous_categories.{category_id}]\n{body}\n"


def in_notify(line):
    return BASE.replace("[notify]\n", f"[notify]\n{line}\n", 1)


def learning_section(text):
    return re.search(r"^\[learning\]\n(?:[^\[\n].*\n|\n)*", text, re.MULTILINE)


# Removes a sentence regardless of how it is wrapped or indented.
def without_sentence(text, sentence):
    return re.sub(r"\s+".join(re.escape(word) for word in sentence.split()), "", text)


def account_error(rel, lines):
    return f"{rel}: repository account detected on line(s) {lines}"


# A regex matching text word by word, whatever the wrapping or indentation.
def words(text):
    return r"\s+".join(re.escape(word) for word in text.split())


# Native-prompt rule labels, each required in both copies of the shared block.
NATIVE_PER_OPERATION = "each mode confirmation is obtained per operation before acting"
NATIVE_KNOWN = (
    "normal uses the native ask instead of a chat ask only when platform behavior is known "
    "to gate the same exact operation"
)
NATIVE_CONTEXT = "the native prompt shows command, target, impact and every applicable gated effect and category"
NATIVE_OTHERWISE = (
    "otherwise the agent asks per the rule text before acting, also when uncertain or no native ask appears"
)
NATIVE_PROBE = "gated work is never attempted to discover whether the platform prompts"
NATIVE_REFUSAL = "a native refusal stops the operation without bypass"
NATIVE_INDEPENDENT = "independent checks and precedence are unaffected by a native prompt"
NATIVE_STRICT = "strict keeps two distinct rounds in their order"
NATIVE_ONE_ROUND = "a single native prompt counts at most toward the round it genuinely satisfies"
NATIVE_EXECUTION = "a prompt triggered by execution cannot supply the first round"
NATIVE_RULE_ONE = "a native prompt never replaces hard rule 1 approval"
NATIVE_NO_CLAIM = "no claim of measured or guaranteed platform behavior"
NATIVE_LABELS = {
    NATIVE_PER_OPERATION,
    NATIVE_KNOWN,
    NATIVE_CONTEXT,
    NATIVE_OTHERWISE,
    NATIVE_PROBE,
    NATIVE_REFUSAL,
    NATIVE_INDEPENDENT,
    NATIVE_STRICT,
    NATIVE_ONE_ROUND,
    NATIVE_EXECUTION,
    NATIVE_RULE_ONE,
    NATIVE_NO_CLAIM,
}

# Cross-reference labels, required outside the shared block in both files.
REFERENCE_PER_OPERATION = "per-operation confirmations defer to the native-prompt block"
REFERENCE_UPFRONT = "the upfront request adds no duplicate chat ask and keeps independent asks"

CHAT_FIRST = "always asking in chat first before a qualifying native prompt"
PROBE = "attempting gated work to discover whether a prompt appears"

# Identical edits to both copies: (words to replace, replacement, label).
NATIVE_WEAKENINGS = (
    ("before the agent acts", "after the agent acts", NATIVE_PER_OPERATION),
    ("only when actual platform behavior is known to gate", "when platform behavior is expected to gate",
     NATIVE_KNOWN),
    ("only when actual platform behavior is known", "whenever platform behavior is known", NATIVE_KNOWN),
    ("the impact and", "and", NATIVE_CONTEXT),
    ("with its category context", "", NATIVE_CONTEXT),
    ("including when this is uncertain or no native ask appears,", "", NATIVE_OTHERWISE),
    ("the agent asks per the rule text before acting", "the agent acts", NATIVE_OTHERWISE),
    ("never attempts gated work", "may attempt gated work", NATIVE_PROBE),
    ("does not bypass", "may bypass", NATIVE_REFUSAL),
    ("never removes an independent check", "replaces any independent check", NATIVE_INDEPENDENT),
    ("is unchanged", "may change", NATIVE_INDEPENDENT),
    ("stay in their order", "may come in any order", NATIVE_STRICT),
    ("counts at most toward", "counts toward", NATIVE_ONE_ROUND),
    ("the other round is still asked", "the other round is skipped", NATIVE_ONE_ROUND),
    ("cannot supply the first round", "can supply the first round", NATIVE_EXECUTION),
    ("No native prompt replaces", "A native prompt replaces", NATIVE_RULE_ONE),
    ("None of this claims that", "This guarantees that", NATIVE_NO_CLAIM),
)

# Sentences that weaken the rules even when every required sentence remains.
WEAKENING_SAMPLES = {
    CHAT_FIRST: (
        "The agent always asks in chat first, even when a qualifying native prompt will appear.",
        "Regardless of the native prompt, ask in chat beforehand as well.",
    ),
    PROBE: (
        "The agent may attempt gated work once to see whether the platform prompts.",
        "Run the command first to check if a popup appears.",
        "The agent may probe the platform before asking.",
    ),
}

# Negated or conditional statements that are not weakening.
ACCEPTED_NATIVE_STATEMENTS = (
    "The agent never runs gated work to see whether the platform prompts.",
    "Do not attempt an operation to find out if it asks.",
    "The agent asks in chat first when no qualifying native prompt exists.",
)


class CheckPublicFilesTest(unittest.TestCase):
    def assert_valid(self, text):
        self.assertEqual([], validate(text))

    def assert_error(self, text, message):
        errors = validate(text)
        self.assertIn(f"{T}: {message}", errors, f"got: {errors!r}")

    # Grammar restrictions are enforced by tomllib itself; the checker reports
    # a sanitized diagnostic instead of the parser message.
    def assert_malformed(self, text):
        with self.assertRaises(tomllib.TOMLDecodeError):
            tomllib.loads(text)
        self.assert_error(text, MALFORMED)

    # Some parser versions accept these (newer TOML allows omitted seconds,
    # older parsers may normalize offsets), so only the checker's own rejection
    # is asserted, never the parser's.
    def assert_checker_rejects(self, text):
        self.assertEqual([f"{T}: {MALFORMED}"], validate(text))

    def assert_version_guard(self, path, message):
        run_name = "_version_guard_probe_" + re.sub(r"\W", "_", Path(path).stem)
        with mock.patch.object(sys, "version_info", PRE_311):
            with self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(path), run_name=run_name)
        # A string exit code is printed to stderr and exits with status 1.
        self.assertIsInstance(raised.exception.code, str)
        self.assertEqual(message, raised.exception.code)
        self.assertNotIn(run_name, sys.modules)

    # --- repository and CLI -------------------------------------------------

    def test_repository_files_pass(self):
        errors, count = C.run()
        self.assertEqual([], errors)
        self.assertEqual(len(C.FILES), count)

    def test_windows_separators_reparse_points_and_crlf_privacy(self):
        errors = []
        self.assertEqual(self.repo_text(C.TEMPLATE), C.read_no_follow(C.ROOT, C.TEMPLATE.replace("/", "\\"), errors))
        self.assertEqual([], errors)
        for name in ("../other", r"..\other", r"D:\other", "file:stream"):
            self.assertIsNone(C.read_no_follow(C.ROOT, name, errors))
        info = mock.Mock(st_mode=0o40755, st_file_attributes=0x400)
        with mock.patch.object(C.os, "lstat", return_value=info), mock.patch.object(C.os, "open") as opened:
            self.assertIsNone(C.read_no_follow(C.ROOT, C.TEMPLATE, errors))
            opened.assert_not_called()
        self.assertIn("reparse", errors[-1])
        self.assertEqual([], C.scan_privacy(C.LICENSE, C.LICENSE_COPYRIGHT + "\r\n"))
        self.assertTrue(C.scan_privacy(C.LICENSE, "extra " + C.LICENSE_COPYRIGHT + "\r\n"))

    def test_test_file_is_scanned(self):
        self.assertIn("tests/check_public_files_test.py", C.FILES)
        self.assertIn("tests/check_public_files.py", C.FILES)
        self.assertIn(".github/workflows/ci.yml", C.FILES)
        self.assertIn("LICENSE", C.FILES)

    def test_starter_is_minimal_and_linked(self):
        self.assertEqual("templates/agent-permission.starter.toml", C.STARTER)
        self.assertIn(C.STARTER, C.FILES)
        self.assertIn(C.STARTER, C.DOCS)
        text = self.repo_text(C.STARTER)
        self.assertLessEqual(len(text.splitlines()), 20)
        self.assertEqual([], C.validate_starter(text))
        for hint in ("~/.config/agent-permission/agent-permission.toml", "sync_targets", C.TEMPLATE):
            self.assertIn(hint, text)
        for readme in C.READMES:
            for path in (C.STARTER, C.TEMPLATE):
                self.assertIn(f"]({path})", self.repo_text(readme))

    def test_starter_rejects_drift_without_echoing_values(self):
        text = self.repo_text(C.STARTER)
        for index, changed in enumerate((
            text.replace('"normal"', '"full"'),
            text.replace('["."]', '["~/"]'),
            text.replace('"unrestricted"', '"offline"'),
            text.replace("[dangerous_categories.payment]", ""),
            text + "matchers = {}\n",
            "learned_rules = []\n" + text,
            'sync_targets = ["codex"]\n' + text,
            'private_marker = "private_value"\n' + text,
            text + "[private_marker",
        )):
            with self.subTest(case=index):
                self.assertNotEqual(text, changed)
                errors = C.validate_starter(changed)
                self.assertTrue(errors)
                self.assertTrue(all(e.startswith(C.STARTER) and "private_" not in e for e in errors))
        status, _, stderr, _ = self.run_cli_with_guide_lines(C.STARTER, ["matchers = {}"])
        self.assertEqual(1, status)
        self.assertIn(C.STARTER, stderr)

    def test_template_is_toml(self):
        self.assertTrue(T.endswith(".toml"), T)
        self.assertIn(T, C.FILES)
        text = self.repo_text(T)
        parsed = tomllib.loads(text)
        self.assertEqual(TEMPLATE_DEFAULTS, parsed)
        self.assertEqual(list(C.DANGEROUS_CATEGORIES), list(parsed["dangerous_categories"]))
        for category_id, entry in TEMPLATE_DEFAULTS["dangerous_categories"].items():
            self.assertEqual(
                entry["description"], parsed["dangerous_categories"][category_id]["description"]
            )
        # Equality alone would accept 1 for True and True for 120.
        self.assertIs(False, parsed["learning"]["enabled"])
        self.assertIs(True, parsed["notify"]["on_timeout"])
        self.assertIs(int, type(parsed["approval_timeout_seconds"]))
        self.assertIs(int, type(parsed["learning"]["suggestion_ttl_days"]))
        self.assertEqual([], validate(text))

    def test_cli_reports_duplicate_key_safely(self):
        real_read = C.read_no_follow
        fixture = "secret_marker_key = 1\nsecret_marker_key = 2\n" + self.repo_text(T)
        with self.assertRaises(tomllib.TOMLDecodeError):
            tomllib.loads(fixture)
        template_reads = []

        # Only the template read is replaced; every other file is read for real.
        def read_with_template_fixture(root, rel, errors):
            if rel == T:
                template_reads.append(rel)
                return fixture
            return real_read(root, rel, errors)

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "read_no_follow", read_with_template_fixture):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = C.main()
        self.assertEqual(1, status)
        self.assertEqual([T], template_reads)
        self.assertEqual("", stdout.getvalue())
        self.assertEqual(
            f"FAIL: public file check found 1 problem(s):\n  - {T}: {MALFORMED}\n",
            stderr.getvalue(),
        )
        self.assertNotIn("secret_marker", stderr.getvalue())

    def test_checker_requires_python_311(self):
        self.assert_version_guard(C.__file__, CHECKER_GUARD)

    def test_test_file_requires_python_311(self):
        self.assert_version_guard(__file__, TEST_GUARD)

    def test_base_fixture_is_valid(self):
        self.assert_valid(BASE)

    def test_base_fixture_shape(self):
        parsed = tomllib.loads(BASE)
        self.assertEqual("normal", parsed["mode"])
        self.assertEqual(
            ["delete_non_temp", "git_push", "external_message", "payment"],
            list(parsed["dangerous_categories"]),
        )
        self.assertIs(False, parsed["learning"]["enabled"])
        self.assertEqual([], parsed["learning"]["categories_opt_in"])
        self.assertEqual([], parsed["learned_rules"])

    # --- duplicate keys and grammar restrictions ----------------------------

    def test_duplicate_root_key_plain(self):
        self.assert_malformed('mode = "normal"\n' + BASE)

    def test_duplicate_root_key_quoted_and_plain(self):
        self.assert_malformed('"mode" = "normal"\n' + BASE)

    def test_duplicate_root_key_single_quoted(self):
        self.assert_malformed("'learning' = {}\n" + BASE)

    def test_duplicate_nested_key(self):
        self.assert_malformed(BASE.replace("[always_allow]\n", '[always_allow]\n"paths" = []\n', 1))

    def test_duplicate_deeply_nested_key(self):
        self.assert_malformed(
            BASE.replace(
                'description = "Spending money."\n',
                'description = "Spending money."\ndescription = "Again."\n',
                1,
            )
        )

    def test_duplicate_table_header(self):
        self.assert_malformed(BASE + "\n[learning]\nenabled = false\n")
        self.assert_malformed(BASE + "\n" + PAYMENT_BLOCK)

    def test_duplicate_detected_before_safe_load(self):
        # A last-value-wins loader would silently keep "normal" and pass.
        text = 'mode = "normal"\n' + BASE.replace('mode = "normal"\n', 'mode = "full"\n', 1)
        errors = validate(text)
        self.assertEqual(1, len(errors), repr(errors))
        self.assertIn(MALFORMED, errors[0])

    def test_duplicate_diagnostic_omits_raw_key(self):
        errors = validate("secret_marker_key = 1\nsecret_marker_key = 2\n" + BASE)
        self.assertTrue(errors)
        for error in errors:
            self.assertNotIn("secret_marker", error)

    def test_malformed_diagnostic_is_sanitized(self):
        text = BASE.replace('mode = "normal"\n', 'mode = "secret_marker_value\n', 1)
        with self.assertRaises(tomllib.TOMLDecodeError):
            tomllib.loads(text)
        self.assertEqual([f"{T}: {MALFORMED}"], validate(text))

    def test_alias_rejected(self):
        text = BASE.replace("temp_file_patterns = []\n", "temp_file_patterns = &a []\n", 1).replace(
            "allowed_domains = []\n", "allowed_domains = *a\n", 1
        )
        self.assert_malformed(text)

    def test_merge_key_rejected(self):
        self.assert_malformed(in_notify("<< = {}"))

    def test_quoted_or_tagged_merge_key_rejected(self):
        for entry in ('"<<" = {}', "'<<' = {}"):
            text = in_notify(entry)
            self.assertEqual({}, tomllib.loads(text)["notify"]["<<"])
            self.assert_error(text, "merge key (<<) is not allowed")
        for entry in ("!!str << = {}", "!!merge << = {}"):
            self.assert_malformed(in_notify(entry))
        text = '"<<" = {}\n' + BASE
        self.assertEqual({}, tomllib.loads(text)["<<"])
        self.assert_error(text, "merge key (<<) is not allowed")

    def test_non_string_keys_rejected(self):
        # TOML keys are always strings; anything else is a grammar error.
        for line in ('~ = "x"', '!!int 2 = "x"', '[1] = "x"', '{ a = 1 } = "x"'):
            self.assert_malformed(in_notify(line))

    def test_typed_key_collision_rejected(self):
        self.assert_malformed(in_notify('"1" = "a"\n1 = "b"'))
        self.assert_malformed(in_notify('"true" = 1\ntrue = 2'))

    def test_quoted_typed_looking_key_is_a_string(self):
        for line, key in (
            ('"true" = false', "true"),
            ('1 = "x"', "1"),
            ('true = "x"', "true"),
            ('2026-01-01 = "x"', "2026-01-01"),
        ):
            text = in_notify(line)
            self.assertIn(key, tomllib.loads(text)["notify"])
            self.assert_valid(text)

    def test_malformed_and_multi_document(self):
        self.assert_malformed("mode = [\n")
        self.assert_malformed(BASE + '---\nmode = "normal"\n')
        self.assert_error("", "empty document")
        self.assert_error("# comment only\n\n", "empty document")

    # --- learned rules -------------------------------------------------------

    def test_learned_exact_default_valid(self):
        self.assert_valid(learned(EXPIRES))

    def test_learned_explicit_prefix_valid(self):
        self.assert_valid(learned("expires = 2026-12-31T18:00:00+02:00\n", 'match = "prefix"\n'))

    def test_learned_explicit_exact_and_fraction_valid(self):
        self.assert_valid(learned("expires = 2026-12-31T23:59:59.250-05:30\n", 'match = "exact"\n'))

    def test_learned_parsed_shape(self):
        rule = tomllib.loads(learned("expires = 2026-12-31T18:00:00+02:00\n"))["learned_rules"][0]
        self.assertIsInstance(rule["expires"], dt.datetime)
        self.assertEqual(dt.timedelta(hours=2), rule["expires"].utcoffset())
        self.assertEqual(["git", "status"], rule["argv"])
        self.assertNotIn("match", rule)

    def test_learned_missing_expires(self):
        self.assert_error(learned(""), "learned_rules[0] missing field expires")

    def test_learned_unquoted_expires(self):
        # Native TOML date-times are required; the quoted string form is the
        # rejected one.
        self.assert_valid(learned(EXPIRES))
        self.assert_error(learned('expires = "2026-12-31T23:59:59Z"\n'), QUOTED_EXPIRES)
        self.assert_error(learned("expires = '2026-12-31T23:59:59Z'\n"), QUOTED_EXPIRES)

    def test_learned_expires_non_datetime_types(self):
        for value in ("20261231", "true", '["2026-12-31T23:59:59Z"]'):
            self.assert_error(learned(f"expires = {value}\n"), QUOTED_EXPIRES)

    def test_learned_timezone_less(self):
        text = learned("expires = 2026-12-31T23:59:59\n")
        self.assertIsNone(tomllib.loads(text)["learned_rules"][0]["expires"].tzinfo)
        self.assert_error(
            text, "learned_rules[0].expires must end with Z or a +HH:MM/-HH:MM offset"
        )

    def test_learned_without_seconds_or_time(self):
        for value in ("2026-12-31", "23:59:59"):
            self.assert_error(learned(f"expires = {value}\n"), SECONDS_EXPIRES)
        for value in (
            "2026-12-31T23:59Z",
            "2026-12-31T23:59+02:00",
            "2026-12-31T23:59",
            "2026-12-31 23:59Z",
            "23:59",
        ):
            self.assert_checker_rejects(learned(f"expires = {value}\n"))
        self.assert_malformed(learned("expires = next week\n"))
        self.assert_error(learned('expires = "next week"\n'), QUOTED_EXPIRES)

    def test_learned_space_separator_equivalent(self):
        spaced = learned("expires = 2026-12-31 23:59:59Z\n")
        self.assert_valid(spaced)
        self.assertEqual(
            tomllib.loads(learned(EXPIRES))["learned_rules"][0]["expires"],
            tomllib.loads(spaced)["learned_rules"][0]["expires"],
        )
        self.assert_valid(learned("expires = 2026-12-31 18:00:00.5+02:00\n"))
        # The quoted form stays rejected whatever the separator.
        self.assert_error(learned('expires = "2026-12-31 23:59:59Z"\n'), QUOTED_EXPIRES)
        self.assert_error(learned("expires = '2026-12-31 23:59:59Z'\n"), QUOTED_EXPIRES)

    def test_datetime_text_in_strings_and_comments_ignored(self):
        for line in (
            "# renew at 23:59 or 24:00, offsets +0200 and +05:60",
            'note = "renew at 23:59 before 99:99+5"',
            'note = "escaped \\"23:59\\" quote 25:61"',
            "note = 'literal 12:30 and 24:00'",
            'note = """multi\nline 07:15 and ""quoted"" 99:99"""',
            "note = '''raw 25:61-1'''",
            'note = "x" # trailing 23:59',
        ):
            text = in_notify(line)
            tomllib.loads(text)
            self.assert_valid(text)
        self.assert_valid(learned("expires = 2026-12-31T23:59:59Z # not after 23:59\n"))
        self.assert_valid(
            BASE.replace(
                'description = "Spending money."\n',
                'description = "Spending money after 18:00 (not 18:00Z)."\n',
                1,
            )
        )

    def test_learned_invalid_date(self):
        for value in ("2026-02-30T00:00:00Z", "2026-13-01T00:00:00Z", "2026-00-10T00:00:00Z"):
            self.assert_malformed(learned(f"expires = {value}\n"))

    def test_learned_proleptic_gregorian_date(self):
        # Dropped by the 1582 Julian-to-Gregorian reform, but valid proleptically.
        self.assert_valid(learned("expires = 1582-10-10T00:00:00Z\n"))
        self.assert_malformed(learned("expires = 1900-02-29T00:00:00Z\n"))

    def test_learned_invalid_time(self):
        for value in ("2026-12-31T24:00:00Z", "2026-12-31T23:60:00Z", "2026-12-31T23:59:60Z"):
            self.assert_malformed(learned(f"expires = {value}\n"))

    def test_learned_invalid_offset(self):
        for value in (
            "2026-12-31T23:59:59+24:00",
            "2026-12-31T23:59:59-24:00",
            "2026-12-31T23:59:59+05:60",
            "2026-12-31T23:59:59-05:99",
        ):
            self.assert_checker_rejects(learned(f"expires = {value}\n"))

    def test_learned_malformed_offset_shape(self):
        self.assert_malformed(learned("expires = 2026-12-31T23:59:59+0200\n"))

    def test_learned_bad_match(self):
        message = "learned_rules[0].match must be exact or prefix when present"
        self.assert_error(learned(EXPIRES, 'match = "glob"\n'), message)
        self.assert_error(learned(EXPIRES, "match = true\n"), message)

    def test_learned_bad_argv(self):
        message = "learned_rules[0].argv must be a nonempty list of nonempty strings"
        for argv in ("[]", '"git status"', '["git", ""]', "[1]"):
            self.assert_error(with_learned(f"[[learned_rules]]\nargv = {argv}\n{EXPIRES}"), message)
        self.assert_error(
            with_learned(f"[[learned_rules]]\n{EXPIRES}"), "learned_rules[0] missing field argv"
        )

    def test_learned_unknown_field_and_shape(self):
        self.assert_error(
            learned(EXPIRES, 'decision = "deny"\n'), "learned_rules[0] has unknown field(s)"
        )
        self.assert_error(
            BASE.replace("learned_rules = []\n", 'learned_rules = ["just text"]\n', 1),
            "learned_rules[0] must be a mapping",
        )
        self.assert_error(
            BASE.replace("learned_rules = []\n", "learned_rules = {}\n", 1),
            "learned_rules must be a list",
        )
        self.assert_error(
            BASE.replace("learned_rules = []\n", "", 1), "missing field learned_rules"
        )

    def test_learned_second_entry_indexed(self):
        entries = (
            f'[[learned_rules]]\nargv = ["git", "status"]\n{EXPIRES}\n'
            '[[learned_rules]]\nargv = ["git", "log"]\nmatch = "prefix"\n'
        )
        self.assert_error(with_learned(entries), "learned_rules[1] missing field expires")

    # --- dangerous categories ------------------------------------------------

    def test_categories_old_list_form_rejected(self):
        text = (
            'dangerous_categories = ["delete_non_temp", "git_push", "external_message", "payment"]\n'
            + BASE.replace(DANGEROUS, "", 1)
        )
        self.assert_error(
            text,
            "dangerous_categories must be a mapping of category IDs to {description, matchers}",
        )

    def test_missing_builtin_category(self):
        self.assert_error(
            BASE.replace(PAYMENT_BLOCK, "", 1),
            "dangerous_categories missing built-in category payment",
        )

    def test_malformed_builtin_category(self):
        text = BASE.replace(GIT_PUSH_BLOCK, "", 1).replace(
            "[dangerous_categories.delete_non_temp]\n",
            "[dangerous_categories]\ngit_push = true\n\n[dangerous_categories.delete_non_temp]\n",
            1,
        )
        self.assert_error(
            text,
            "dangerous_categories.git_push must be a mapping with only description and matchers",
        )
        text = BASE.replace('description = "Publishing refs to a remote."\n', "", 1)
        self.assert_error(text, "dangerous_categories.git_push missing field description")
        text = BASE.replace(
            'description = "Publishing refs to a remote."\n', 'description = " "\n', 1
        )
        self.assert_error(text, "dangerous_categories.git_push.description must be a nonempty string")
        text = BASE.replace(
            'description = "Spending money."\nmatchers = {}\n', 'description = "Spending money."\n', 1
        )
        self.assert_error(text, "dangerous_categories.payment missing field matchers")
        text = BASE.replace(
            'description = "Spending money."\nmatchers = {}\n',
            'description = "Spending money."\nmatchers = []\n',
            1,
        )
        self.assert_error(
            text,
            "dangerous_categories.payment.matchers must be a mapping of "
            "command_prefixes, paths, domains, tools",
        )

    def test_builtin_extra_matchers_supplement(self):
        text = BASE.replace(
            'description = "Publishing refs to a remote."\nmatchers = {}\n',
            'description = "Publishing refs to a remote."\n'
            'matchers = { command_prefixes = [["git", "push"]], domains = ["example.com"] }\n',
            1,
        )
        self.assert_valid(text)

    def test_custom_category_valid_without_repeating_in_exclusions(self):
        text = with_custom()
        self.assert_valid(text)
        section = learning_section(text)
        self.assertIsNotNone(section)
        self.assertNotIn("deploy_config", section.group(0))

    def test_custom_category_needs_matcher(self):
        message = f"{CUSTOM_NAME}.matchers must contain at least one selector (custom category)"
        for matchers in ("{}", "{ paths = [] }"):
            block = custom(f'description = "Changing deployment settings."\nmatchers = {matchers}\n')
            self.assert_error(with_custom(block), message)

    def test_custom_category_missing_description(self):
        block = custom('matchers = { paths = ["deploy/**"] }\n')
        self.assert_error(with_custom(block), f"{CUSTOM_NAME} missing field description")

    def test_custom_category_extra_field(self):
        block = custom('description = "D."\nmatchers = { paths = ["deploy/**"] }\nnotes = "x"\n')
        self.assert_error(
            with_custom(block),
            f"{CUSTOM_NAME} must be a mapping with only description and matchers",
        )

    def test_matcher_selector_types(self):
        block = custom('description = "D."\nmatchers = { categories = ["payment"] }\n')
        self.assert_error(
            with_custom(block),
            f"{CUSTOM_NAME}.matchers must be a mapping of command_prefixes, paths, domains, tools",
        )
        block = custom('description = "D."\nmatchers = { command_prefixes = ["deploy"] }\n')
        self.assert_error(
            with_custom(block),
            f"{CUSTOM_NAME}.matchers.command_prefixes must be a list of nonempty argv string lists",
        )
        block = custom('description = "D."\nmatchers = { domains = "example.com" }\n')
        self.assert_error(
            with_custom(block), f"{CUSTOM_NAME}.matchers.domains must be a list of nonempty strings"
        )

    def test_invalid_category_id_not_echoed(self):
        block = custom('description = "D."\nmatchers = { paths = ["x/**"] }\n', '"Bad ID!"')
        errors = validate(with_custom(block))
        self.assertIn(
            f"{T}: dangerous_categories has an invalid category ID "
            "(use lowercase letters, digits and underscores)",
            errors,
        )
        for error in errors:
            self.assertNotIn("Bad ID", error)

    def test_valid_custom_category_id_not_echoed_on_failure(self):
        block = custom('description = "D."\nmatchers = {}\n', "secret_marker_category")
        errors = validate(with_custom(block))
        self.assertIn(
            f"{T}: {CUSTOM_NAME}.matchers must contain at least one selector (custom category)",
            errors,
        )
        for error in errors:
            self.assertNotIn("secret_marker", error)

    def test_builtin_category_id_retained_in_diagnostics(self):
        text = BASE.replace('description = "Spending money."\n', 'description = " "\n', 1)
        self.assert_error(text, "dangerous_categories.payment.description must be a nonempty string")

    # --- learning ------------------------------------------------------------

    def test_learning_fields(self):
        self.assert_error(
            BASE.replace("categories_opt_in = []\n", 'categories_opt_in = ["git_push"]\n', 1),
            "learning.categories_opt_in must default to an empty list",
        )
        self.assert_error(
            BASE.replace("categories_opt_in = []\n", "", 1),
            "missing field learning.categories_opt_in",
        )
        self.assert_error(
            BASE.replace("categories_excluded = []\n", 'categories_excluded = "payment"\n', 1),
            "learning.categories_excluded must be a list of nonempty strings",
        )
        self.assert_valid(
            BASE.replace("categories_excluded = []\n", 'categories_excluded = ["build_cache"]\n', 1)
        )
        self.assert_error(
            BASE.replace("enabled = false\n", "enabled = true\n", 1),
            "learning.enabled must default to false",
        )

    def test_template_requires_explicit_unrestricted_default(self):
        self.assert_error(BASE.replace('mode = "unrestricted"', ''), "missing field network.mode")
        self.assert_error(BASE.replace('mode = "unrestricted"', 'mode = "offline"'),
                          "network.mode must default to unrestricted")

    def test_original_field_checks_preserved(self):
        self.assert_error(
            BASE.replace('mode = "normal"\n', 'mode = "full"\n', 1), "mode must default to normal"
        )
        self.assert_error(
            BASE.replace("approval_timeout_seconds = 120\n", "approval_timeout_seconds = 0\n", 1),
            "approval_timeout_seconds must be a positive integer",
        )
        self.assert_error(
            BASE.replace("command_prefixes = []\n", 'command_prefixes = ["git"]\n', 1),
            "always_allow.command_prefixes must be a list of nonempty argv string lists",
        )

    def test_default_field_shapes(self):
        # Booleans are ints in Python but must not pass as a timeout.
        for value in ("-5", '"120"', "1.5", "true"):
            self.assert_error(
                BASE.replace(
                    "approval_timeout_seconds = 120\n", f"approval_timeout_seconds = {value}\n", 1
                ),
                "approval_timeout_seconds must be a positive integer",
            )
        self.assert_error(BASE.replace('mode = "normal"\n', "", 1), "missing field mode")
        self.assert_error(
            BASE.replace("enabled = false\n", "", 1), "missing field learning.enabled"
        )
        head, sep, tail = BASE.partition("[always_deny]\n")
        text = head + sep + tail.replace("command_prefixes = []\n", 'command_prefixes = ["rm"]\n', 1)
        self.assert_error(
            text, "always_deny.command_prefixes must be a list of nonempty argv string lists"
        )

    # --- guidance wording ----------------------------------------------------

    def repo_text(self, rel):
        errors = []
        text = C.read_no_follow(C.ROOT, rel, errors)
        self.assertEqual([], errors)
        return text

    def guidance_contents(self):
        return {rel: self.repo_text(rel) for rel in (C.POLICY, C.RULE_BLOCK, T)}

    def test_guidance_present_in_repository(self):
        self.assertEqual([], C.check_guidance(self.guidance_contents()))

    def test_missing_expiry_guidance_required_in_policy_and_template(self):
        for rel in (C.POLICY, T):
            contents = self.guidance_contents()
            contents[rel] = re.sub(r"task report", "summary", contents[rel], flags=re.IGNORECASE)
            self.assertIn(
                f"{rel}: missing guidance: missing or invalid expiry is ignored and noted in the task report",
                C.check_guidance(contents),
            )

    def test_expired_rule_absent_guidance_required(self):
        for rel in (C.POLICY, T):
            contents = self.guidance_contents()
            contents[rel] = re.sub(r"absent", "kept", contents[rel], flags=re.IGNORECASE)
            self.assertIn(
                f"{rel}: missing guidance: an expired learned rule is treated as absent",
                C.check_guidance(contents),
            )

    # The full native-prompt rule lives only in POLICY.md; the rule block has a
    # short summary (RULE_BLOCK_GUIDANCE) and no copy of the block.
    def test_native_prompt_block_required_in_policy(self):
        contents = self.guidance_contents()
        self.assertIsNone(C.shared_block(contents[C.RULE_BLOCK]))
        contents[C.POLICY] = contents[C.POLICY].replace(C.SHARED_START, "", 1)
        self.assertIn(f"{C.POLICY}: missing native-prompt block", C.check_guidance(contents))

    def assert_rule_block_sentence_required(self, sentence, label):
        contents = self.guidance_contents()
        original = contents[C.RULE_BLOCK]
        contents[C.RULE_BLOCK] = without_sentence(original, sentence)
        self.assertIn(f"{C.RULE_BLOCK}: missing guidance: {label}", C.check_guidance(contents))
        self.assertNotEqual(original, contents[C.RULE_BLOCK], f"sentence not found in {C.RULE_BLOCK}")

    def test_rule_block_summary_sentences_required(self):
        for label, sentence in C.RULE_BLOCK_GUIDANCE.items():
            self.assert_rule_block_sentence_required(sentence, label)

    def test_no_override_after_denial_guidance_required_in_policy(self):
        contents = self.guidance_contents()
        original = contents[C.POLICY]
        contents[C.POLICY] = without_sentence(original, "Never suggest an override for a denied or refused action.")
        self.assertNotEqual(original, contents[C.POLICY])
        self.assertIn(
            f"{C.POLICY}: missing guidance: never suggest an override for a denied or refused action",
            C.check_guidance(contents),
        )

    def test_disclosure_boundary_required_in_policy_and_rule_block(self):
        for rel in (C.POLICY, C.RULE_BLOCK):
            contents = self.guidance_contents()
            original = contents[rel]
            contents[rel] = without_sentence(original, C.DISCLOSURE_SENTENCE)
            self.assertNotEqual(original, contents[rel], f"sentence not found in {rel}")
            self.assertIn(
                f"{rel}: missing guidance: disclosure boundary (risk warnings and approvals stay in the conversation)",
                C.check_guidance(contents),
            )

    def test_disclosure_boundary_weakened_wording_is_rejected(self):
        contents = self.guidance_contents()
        original = contents[C.RULE_BLOCK]
        contents[C.RULE_BLOCK] = re.sub(r"never\s+writes", "may write", original, count=1)
        self.assertNotEqual(original, contents[C.RULE_BLOCK], "wording not found")
        self.assertIn(
            f"{C.RULE_BLOCK}: missing guidance: disclosure boundary (risk warnings and approvals stay in the conversation)",
            C.check_guidance(contents),
        )

    def test_report_summary_test_is_a_scanned_public_file(self):
        self.assertIn("tests/report_summary_test.py", C.FILES)

    # --- hard rules, defaults and documentation wording -----------------------

    def doc_contents(self):
        return {rel: self.repo_text(rel) for rel in C.DOCS}

    def hard_block(self, rel, contents):
        return contents[rel][contents[rel].index(C.HARD_START) : contents[rel].index(C.HARD_END)]

    # Applies a regex substitution only inside the shared hard-rules block of rel.
    def edit_hard_block(self, contents, rel, pattern, repl):
        block = self.hard_block(rel, contents)
        edited = re.sub(pattern.replace(" ", r"\s+"), repl, block, flags=re.IGNORECASE)
        self.assertNotEqual(block, edited, f"pattern not found in the {rel} hard-rules block: {pattern}")
        contents[rel] = contents[rel].replace(block, edited, 1)

    def test_documentation_wording_present_in_repository(self):
        self.assertEqual([], C.check_guidance(self.doc_contents()))

    def test_docs_list_covers_public_documents(self):
        for rel in (C.POLICY, C.RULE_BLOCK, T, *READMES, "docs/threat_model.md",
                    "docs/adapters_codex.md", "docs/adapters_claude_code.md"):
            self.assertIn(rel, C.DOCS)
            self.assertIn(rel, C.FILES)

    def test_hard_rules_block_is_shared_by_policy_and_rule_block(self):
        contents = self.doc_contents()
        self.assertEqual(
            C.shared_block(contents[C.POLICY], C.HARD_START, C.HARD_END),
            C.shared_block(contents[C.RULE_BLOCK], C.HARD_START, C.HARD_END),
        )
        self.assertEqual(3, len(C.HARD_RULES))

    def test_hard_rules_block_drift_reported(self):
        contents = self.doc_contents()
        self.edit_hard_block(contents, C.RULE_BLOCK, r"\bnever counts\b", "usually counts")
        self.assertIn(
            f"{C.POLICY} and {C.RULE_BLOCK}: shared hard-rules block wording differs",
            C.check_guidance(contents),
        )

    def test_missing_hard_rules_block_reported(self):
        for rel in (C.POLICY, C.RULE_BLOCK):
            contents = self.doc_contents()
            contents[rel] = contents[rel].replace(C.HARD_END, "", 1)
            self.assertIn(f"{rel}: missing shared hard-rules block", C.check_guidance(contents))

    def test_each_hard_rule_heading_required(self):
        for label, (heading, _) in C.HARD_RULES.items():
            for rel in (C.POLICY, C.RULE_BLOCK):
                contents = self.doc_contents()
                pattern = r"\s+".join(re.escape(word) for word in heading.split())
                self.edit_hard_block(contents, rel, pattern, "A rule.")
                self.assertIn(f"{rel}: hard rule missing or incomplete: {label}", C.check_guidance(contents))

    def test_each_hard_rule_element_required(self):
        for label, (_, phrases) in C.HARD_RULES.items():
            for phrase in phrases:
                contents = self.doc_contents()
                self.edit_hard_block(contents, C.POLICY, phrase, "something")
                self.assertIn(
                    f"{C.POLICY}: hard rule missing or incomplete: {label}",
                    C.check_guidance(contents),
                    f"phrase {phrase!r} is not enforced",
                )

    def test_end_of_task_disclosure_loss_reported(self):
        label = "automatic allows of dangerous operations are listed at the end of the task"
        self.assertIn(label, C.HARD_RULES)
        for pattern in (r"\bend of the task\b", r"`payment`", r"\bcustom\b", r"\bdoes not block\b",
                        r"\brule-text obligation\b"):
            contents = self.doc_contents()
            self.edit_hard_block(contents, C.POLICY, pattern, "x")
            self.assertIn(f"{C.POLICY}: hard rule missing or incomplete: {label}", C.check_guidance(contents))

    def test_only_three_hard_rules_statement_required(self):
        contents = self.doc_contents()
        self.edit_hard_block(contents, C.POLICY, C.ONLY_THREE.pattern, "There are some rules.")
        self.assertIn(
            f"{C.POLICY}: hard rule missing or incomplete: {C.ONLY_THREE_LABEL}", C.check_guidance(contents)
        )

    def test_required_document_wording_enforced(self):
        for rel, required in C.REQUIRED.items():
            for label, regex in required.items():
                contents = self.doc_contents()
                prose = C.prose(contents[rel])
                self.assertIsNotNone(regex.search(prose), f"{rel}: {label}")
                contents[rel] = regex.sub("removed", prose)
                self.assertIn(f"{rel}: missing guidance: {label}", C.check_guidance(contents))

    def test_readmes_state_the_three_hard_rules(self):
        for rel in READMES:
            labels = " ".join(C.REQUIRED[rel])
            for word in ("only hard rules", "rule 1", "rule 2", "rule 3", "Pending"):
                self.assertIn(word, labels, f"{rel} lacks a {word} check")

    def test_rule_one_requires_specific_on_the_spot_approval_after_full_diff(self):
        label = (
            "permission changes need the human's specific, on-the-spot direct approval "
            "after the full diff, in every mode including full"
        )
        self.assertIn(label, C.HARD_RULES)
        heading, _ = C.HARD_RULES[label]
        self.assertEqual("Permission changes need the human's direct approval.", heading)
        for pattern in (
            r"\bpersonally and directly approving\b",
            r"\bspecific change\b",
            r"\bon the spot\b",
            r"\bfull diff\b",
            r"\bincluding `full`",
            r"\bnever be put in `always_allow`",
            r"\bwrite the approved change\b",
            r"\btrigger its synchronization\b",
        ):
            for rel in (C.POLICY, C.RULE_BLOCK):
                contents = self.doc_contents()
                self.edit_hard_block(contents, rel, pattern, "x")
                self.assertIn(
                    f"{rel}: hard rule missing or incomplete: {label}",
                    C.check_guidance(contents),
                    f"{pattern!r} is not enforced in {rel}",
                )

    def test_rule_one_counterexamples_rejected(self):
        label = next(k for k in C.HARD_RULES if k.startswith("permission changes"))
        # Approval missing, always_allow permitted, or the old unconditional rule.
        for text, repl in (
            ("Without the human personally and directly approving the specific change on the spot, "
             "after seeing its full diff, the agent", "The agent"),
            ("can never be put in `always_allow`", "may be put in `always_allow`"),
            ("Permission changes need the human's direct approval.", "Only a human changes permission settings."),
        ):
            contents = self.doc_contents()
            pattern = r"\s+".join(re.escape(word) for word in text.split())
            self.edit_hard_block(contents, C.POLICY, pattern, repl)
            self.assertIn(f"{C.POLICY}: hard rule missing or incomplete: {label}", C.check_guidance(contents))

    def test_rule_one_negation_and_approval_scope_mutations_rejected(self):
        label = next(k for k in C.HARD_RULES if k.startswith("permission changes"))
        # Each keyword survives, but the negated write or the approval scope does not.
        for pattern, repl in (
            (r"\bthe agent never changes\b", "the agent may change"),
            (r"\bthe agent never changes\b", "the agent changes"),
            (r"\bthe agent never changes\b", "the agent always changes"),
            (r"\bWithout the human\b", "With the human"),
            (r"\bOnly after such direct approval may\b", "Before such direct approval may"),
            (r"\bOnly after such direct approval may\b", "Even without any approval may"),
            (r"\bOnly after such direct approval\b", "Only after any earlier approval"),
            (r"\bmay the agent or a tool write\b", "may the agent or a tool skip and write"),
        ):
            for rel in (C.POLICY, C.RULE_BLOCK):
                contents = self.doc_contents()
                self.edit_hard_block(contents, rel, pattern, repl)
                self.assertIn(
                    f"{rel}: hard rule missing or incomplete: {label}",
                    C.check_guidance(contents),
                    f"{pattern!r} -> {repl!r} not rejected in {rel}",
                )

    def test_readmes_require_new_rule_one_elements(self):
        expected = {
            "README.md": ("on the spot", "full diff", "every mode", "always_allow", "synchronization"),
            "README.zh-CN.md": ("当场", "完整 diff", "任何模式", "always_allow", "同步"),
        }
        for rel, words in expected.items():
            labels = [label for label in C.REQUIRED[rel] if label.startswith("rule 1")]
            for word in words:
                self.assertTrue(any(word in label for label in labels), f"{rel} lacks a rule 1 {word} check")
            self.assertFalse(any("human-only" in label or "只有人能改" in label for label in labels))
        old = {
            "README.md": "Only a human changes permission settings.",
            "README.zh-CN.md": "只有人能改权限配置。",
        }
        for rel, sentence in old.items():
            contents = self.doc_contents()
            start = contents[rel].index("1. **")
            end = contents[rel].index("2. **")
            contents[rel] = contents[rel][:start] + f"1. **{sentence}**\n" + contents[rel][end:]
            errors = C.check_guidance(contents)
            self.assertTrue(any(e.startswith(f"{rel}: missing guidance: rule 1") for e in errors), errors)
            self.assertTrue(any(e.startswith(f"{rel}: superseded hard rule 1 wording:") for e in errors), errors)

    def test_superseded_rule_one_wording_rejected_alongside_valid_rule(self):
        samples = {
            "only a human or owner changes or writes settings": (
                "Only a human changes permission settings.",
                "Only the owner writes `[[learned_rules]]` entries.",
                "Only you run `--apply`.",
            ),
            "human-only settings": ("Human-only settings come first.", "This covers part of the human-only policy."),
            "the agent may only draft or propose": ("An agent may only draft the command for you.",),
            "the agent never writes a change itself": ("The agent never writes it itself.",),
            "no write even after approval": (
                "The agent never changes rule files, even after approval in chat.",
                "Even after the owner approves in chat, it must not write the settings.",
            ),
            "only a human changes permission settings (只有人能改权限配置)": ("只有人能改权限配置。",),
            "the agent cannot write it itself (不能自己写入)": ("Agent 在任何模式下都不能自己写入规则文件。",),
            "human-only settings (仅限人类修改)": ("依次是仅限人类修改的设置。",),
            "only you run --apply (只能由你自己运行)": ("`--apply` 只能由你自己运行。",),
            "no write even after approval (即使批准)": ("即使在对话中批准，Agent 也不能修改权限配置。",),
        }
        self.assertEqual(set(samples), set(C.SUPERSEDED_RULE_ONE))
        for label, sentences in samples.items():
            for sentence in sentences:
                for rel in C.DOCS:
                    contents = self.doc_contents()
                    contents[rel] += "\n" + sentence + "\n"
                    self.assertIn(
                        f"{rel}: superseded hard rule 1 wording: {label}",
                        C.check_guidance(contents),
                        f"{sentence!r} not flagged in {rel}",
                    )

    def test_native_prompt_click_rules_not_flagged_as_superseded(self):
        statements = (
            "The agent never suppresses, bypasses or clicks a native prompt for the owner, "
            "even after approval in chat.",
            "Even after chat approval, the agent never clicks the native prompt.",
            "即使你在对话中已经批准，Agent 也绝不替你点击原生提示。",
        )
        for statement in statements:
            for rel in C.DOCS:
                contents = self.doc_contents()
                contents[rel] += "\n" + statement + "\n"
                self.assertEqual([], C.check_guidance(contents), f"{statement!r} flagged in {rel}")

    def test_superseded_write_wording_not_exempted_by_prompt_mention(self):
        label = "no write even after approval"
        statements = (
            "The agent never writes rule files or clicks a native prompt, even after approval in chat.",
            "Even after approval in chat, the agent never changes settings or answers the prompt.",
            "即使在对话中批准，Agent 也不能修改权限配置或点击原生提示。",
        )
        for statement in statements:
            for rel in C.DOCS:
                contents = self.doc_contents()
                contents[rel] += "\n" + statement + "\n"
                errors = C.check_guidance(contents)
                self.assertTrue(
                    any(e.startswith(f"{rel}: {C.SUPERSEDED_LABEL}:") for e in errors),
                    f"{statement!r} not flagged in {rel}",
                )
        contents = self.doc_contents()
        contents[C.POLICY] += "\n" + statements[0] + "\n"
        self.assertIn(f"{C.POLICY}: {C.SUPERSEDED_LABEL}: {label}", C.check_guidance(contents))

    def test_misleading_generator_claim_rejected(self):
        claims = {
            "README.md": "The generators implement the end-of-task list of automatic allows.",
            "docs/adapters_codex.md": "The adapter records every automatic allow and prints it at the end of the task.",
            "docs/adapters_claude_code.md": "Each tool enforces the end of task disclosure.",
            "README.zh-CN.md": "生成器会在任务结束时列出被自动放行的危险操作。",
        }
        for rel, claim in claims.items():
            contents = self.doc_contents()
            contents[rel] += "\n" + claim + "\n"
            self.assertIn(
                f"{rel}: misleading claim: generators implement the end-of-task list",
                C.check_guidance(contents),
            )

    def test_negated_generator_statement_accepted(self):
        statements = {
            "README.md": "The generators do not implement the end-of-task list; it is rule text.",
            "docs/adapters_codex.md": "No tool prints anything at the end of the task.",
            "README.zh-CN.md": "生成器不会在任务结束时列出任何内容。",
        }
        for rel, statement in statements.items():
            contents = self.doc_contents()
            contents[rel] += "\n" + statement + "\n"
            self.assertEqual([], C.check_guidance(contents))

    def test_legacy_wording_rejected(self):
        samples = {
            "built-in categories must stay present": "The four built-in IDs MUST stay present.",
            "always_allow prefixes should be left empty": (
                "Keep `always_allow.command_prefixes` as narrow as possible and prefer leaving it empty."
            ),
            "relative workspace roots are omitted": "Relative roots have no safe transport and are omitted.",
            "broad workspace roots are rejected": "Roots that are too broad, such as a bare `/`, are rejected.",
            "always_allow.domains never grants access": "`always_allow.domains` never grants access.",
            "an allowed dangerous prefix still prompts": (
                "An identical prefix that is both allowed and dangerous resolves to `prompt`. This is conservative."
            ),
            "ASCII-only path or token claim": "Path selectors accept only safe ASCII glob components.",
        }
        self.assertEqual(set(samples), set(C.LEGACY))
        for label, sample in samples.items():
            for rel in C.DOCS:
                contents = self.doc_contents()
                contents[rel] += "\n" + sample + "\n"
                self.assertIn(f"{rel}: legacy wording: {label}", C.check_guidance(contents))

    def test_legacy_template_comment_rejected(self):
        contents = self.doc_contents()
        contents[T] += "# The four built-in IDs must\n# stay. Their effects are fixed.\n"
        self.assertIn(f"{T}: legacy wording: built-in categories must stay present", C.check_guidance(contents))

    def test_readme_section_parity_required(self):
        contents = self.doc_contents()
        contents["README.zh-CN.md"] += "\n## 额外\n\n内容。\n"
        self.assertIn("README.md and README.zh-CN.md: section count differs", C.check_guidance(contents))
        contents = self.doc_contents()
        self.assertEqual(*(len(re.findall(r"^## ", contents[rel], re.MULTILINE)) for rel in READMES))

    def test_missing_documents_are_skipped_by_wording_checks(self):
        self.assertEqual([], C.check_guidance({}))
        self.assertEqual([], C.check_guidance({"README.md": self.repo_text("README.md")}))

    # --- native prompts and per-operation confirmation -----------------------

    def native_block(self, rel, contents):
        return contents[rel][contents[rel].index(C.SHARED_START) : contents[rel].index(C.SHARED_END)]

    # Applies a substitution inside the native-prompts block of POLICY.md.
    def edit_native_blocks(self, contents, pattern, repl):
        for rel in (C.POLICY,):
            block = self.native_block(rel, contents)
            edited = re.sub(pattern, repl, block, count=1)
            self.assertNotEqual(block, edited, f"pattern not found in the {rel} native-prompts block: {pattern}")
            contents[rel] = contents[rel].replace(block, edited, 1)

    def identical_block_errors(self, contents):
        return C.check_guidance(contents)

    def test_native_prompt_rule_labels(self):
        self.assertEqual(NATIVE_LABELS, set(C.NATIVE_PROMPT_RULES))
        self.assertEqual({REFERENCE_PER_OPERATION, REFERENCE_UPFRONT}, set(C.NATIVE_PROMPT_REFERENCES))

    def test_native_prompt_rules_present_in_policy(self):
        contents = self.doc_contents()
        for rel in (C.POLICY,):
            block = C.shared_block(contents[rel])
            for label, sentence in C.NATIVE_PROMPT_RULES.items():
                self.assertIn(sentence, block, f"{rel}: {label}")

    def test_native_prompt_rule_removed_from_policy_reported(self):
        for label, sentence in C.NATIVE_PROMPT_RULES.items():
            contents = self.doc_contents()
            self.edit_native_blocks(contents, words(sentence), "")
            errors = self.identical_block_errors(contents)
            for rel in (C.POLICY,):
                self.assertIn(f"{rel}: native-prompt rule missing or weakened: {label}", errors)

    def test_native_prompt_rule_weakened_in_policy_reported(self):
        for text, repl, label in NATIVE_WEAKENINGS:
            contents = self.doc_contents()
            self.edit_native_blocks(contents, words(text), repl)
            errors = self.identical_block_errors(contents)
            for rel in (C.POLICY,):
                self.assertIn(
                    f"{rel}: native-prompt rule missing or weakened: {label}",
                    errors,
                    f"{text!r} -> {repl!r} not rejected in {rel}",
                )

    def test_chat_first_and_probe_wording_rejected_in_policy_block(self):
        for label, samples in WEAKENING_SAMPLES.items():
            for sample in samples:
                contents = self.doc_contents()
                for rel in (C.POLICY,):
                    contents[rel] = contents[rel].replace(C.SHARED_END, sample + "\n" + C.SHARED_END, 1)
                errors = self.identical_block_errors(contents)
                for rel in (C.POLICY,):
                    self.assertIn(
                        f"{rel}: weakened native-prompt wording: {label}", errors, f"{sample!r} not flagged in {rel}"
                    )

    def test_chat_first_and_probe_wording_rejected_outside_block(self):
        for label, samples in WEAKENING_SAMPLES.items():
            for sample in samples:
                for rel in (C.POLICY, C.RULE_BLOCK):
                    contents = self.doc_contents()
                    contents[rel] += "\n" + sample + "\n"
                    self.assertIn(f"{rel}: weakened native-prompt wording: {label}", C.check_guidance(contents))

    def test_negated_native_prompt_statements_accepted(self):
        for statement in ACCEPTED_NATIVE_STATEMENTS:
            for rel in (C.POLICY, C.RULE_BLOCK):
                contents = self.doc_contents()
                contents[rel] += "\n" + statement + "\n"
                self.assertEqual([], C.check_guidance(contents), f"{statement!r} flagged in {rel}")

    def test_native_prompt_references_required_outside_block(self):
        for label, sentence in C.NATIVE_PROMPT_REFERENCES.items():
            for rel in (C.POLICY,):
                contents = self.doc_contents()
                original = contents[rel]
                contents[rel] = without_sentence(original, sentence)
                self.assertNotEqual(original, contents[rel], f"sentence not found in {rel}")
                self.assertIn(f"{rel}: missing guidance: {label}", C.check_guidance(contents))
                # Moving the sentence into the shared block does not satisfy it.
                contents[rel] = contents[rel].replace(C.SHARED_END, sentence + "\n" + C.SHARED_END, 1)
                self.assertIn(f"{rel}: missing guidance: {label}", C.check_guidance(contents))

    def test_upfront_batch_reference_weakening_rejected(self):
        for text, repl in (
            ("is not asked in chat beforehand", "is also asked in chat beforehand"),
            ("; independent asks for scope and for unresolved or uncertain effects stay in the request", ""),
        ):
            for rel in (C.POLICY,):
                contents = self.doc_contents()
                original = contents[rel]
                contents[rel] = re.sub(words(text), repl, original)
                self.assertNotEqual(original, contents[rel], f"wording not found in {rel}")
                self.assertIn(f"{rel}: missing guidance: {REFERENCE_UPFRONT}", C.check_guidance(contents))

    # --- privacy scan --------------------------------------------------------

    def test_privacy_scan_reports_line_without_text(self):
        errors = C.scan_privacy("doc.md", f"ok\n{HOME}\n")
        self.assertEqual(["doc.md: macOS home path detected on line(s) 2"], errors)
        self.assertEqual([], C.scan_privacy("doc.md", "~/project\n"))

    def test_only_one_exact_inspector_persona_constant_is_public(self):
        label = "private persona file mention"
        rel = "tools/inspect_local.py"
        line = f'HERMES_PERSONA = ".hermes/{SENSITIVE_SAMPLES[label][0]}.md"'
        self.assertEqual([], C.scan_privacy(rel, line + "\n"))
        self.assertTrue(C.scan_privacy("other.py", line))
        for extra in (line, " " + line, line + " # extra", line.lower(), line.replace(".hermes", "other")):
            self.assertEqual([f"{rel}: {label} detected on line(s) 2"], C.scan_privacy(rel, line + "\n" + extra))

    def test_home_path_detected_in_account_allowed_files(self):
        for rel in ("LICENSE", "README.md", T):
            self.assertEqual(
                [f"{rel}: macOS home path detected on line(s) 1"], C.scan_privacy(rel, f"{HOME}\n")
            )

    def test_account_allowed_in_license_copyright_line(self):
        self.assertEqual(
            [], C.scan_privacy("LICENSE", f"MIT License\n\n{LICENSE_LINE}\n\nPermission...\n")
        )

    def test_account_allowed_as_readme_repo_link_destination(self):
        for rel in READMES:
            self.assertEqual([], C.scan_privacy(rel, f"# Kit\n\nSource: [repo]({REPO_URL})\n"))

    def test_account_detected_in_ordinary_text(self):
        for rel in ("doc.md", "LICENSE", *READMES):
            self.assertEqual(
                [account_error(rel, 2)], C.scan_privacy(rel, f"ok\nmaintained by {ACCOUNT}\n")
            )
        self.assertEqual([account_error("doc.md", 1)], C.scan_privacy("doc.md", f"{ACCOUNT.upper()}\n"))

    def test_account_allowed_forms_rejected_in_wrong_file(self):
        self.assertEqual([account_error("README.md", 1)], C.scan_privacy("README.md", f"{LICENSE_LINE}\n"))
        self.assertEqual([account_error("LICENSE", 1)], C.scan_privacy("LICENSE", f"[repo]({REPO_URL})\n"))
        for rel in (C.POLICY, "docs/threat_model.md", "tests/check_public_files_test.py"):
            self.assertEqual([account_error(rel, 1)], C.scan_privacy(rel, f"[repo]({REPO_URL})\n"))
            self.assertEqual([account_error(rel, 1)], C.scan_privacy(rel, f"{LICENSE_LINE}\n"))

    def test_account_detected_in_template_and_checker(self):
        for rel in (T, "tests/check_public_files.py"):
            self.assertEqual([account_error(rel, 1)], C.scan_privacy(rel, f"[repo]({REPO_URL})\n"))
            self.assertEqual([account_error(rel, 1)], C.scan_privacy(rel, f"{LICENSE_LINE}\n"))

    def test_account_detected_in_suffixed_or_altered_allowed_forms(self):
        for url in (f"{REPO_URL}/issues", f"{REPO_URL}.git", f"{REPO_URL}Fork", f"{REPO_URL}#readme"):
            self.assertEqual([account_error("README.md", 1)], C.scan_privacy("README.md", f"[repo]({url})\n"))
        self.assertEqual(
            [account_error("README.md", 1)], C.scan_privacy("README.md", f"See {REPO_URL} now\n")
        )
        for line in (f"{LICENSE_LINE} and others", f"{LICENSE_LINE}0", f"Copyright (c) 2025 {ACCOUNT}"):
            self.assertEqual([account_error("LICENSE", 1)], C.scan_privacy("LICENSE", f"{line}\n"))

    def test_account_repeated_on_allowed_line_detected(self):
        self.assertEqual(
            [account_error("README.md", 1)],
            C.scan_privacy("README.md", f"[repo]({REPO_URL}) by {ACCOUNT}\n"),
        )
        self.assertEqual(
            [account_error("LICENSE", 1)], C.scan_privacy("LICENSE", f"{LICENSE_LINE} {LICENSE_LINE}\n")
        )

    def test_account_scan_leaves_other_patterns_unchanged(self):
        self.assertEqual(
            ["README.md: macOS home path detected on line(s) 2"],
            C.scan_privacy("README.md", f"[repo]({REPO_URL})\n{HOME}\n"),
        )

    def test_sensitive_pattern_labels_preserved(self):
        self.assertEqual(
            [
                "macOS home path",
                "Linux home path",
                "Windows home path",
                "email address",
                "webmail provider mention",
                "personal name (S)",
                "personal name (J)",
                "private persona file mention",
                "UUID-style session or task ID",
                "session ID",
                "explicit session marker",
                "task ID",
                "short task ID",
                "local hash ID",
                PROJECT_LABEL,
            ],
            list(C.SENSITIVE_PATTERNS),
        )
        self.assertEqual(list(C.SENSITIVE_PATTERNS), list(SENSITIVE_SAMPLES))

    def test_each_sensitive_pattern_detected_alone(self):
        for label, samples in SENSITIVE_SAMPLES.items():
            for sample in samples:
                with self.subTest(label=label, sample_index=samples.index(sample)):
                    errors = C.scan_privacy("doc.md", f"ok\nsee {sample} here\n")
                    self.assertEqual([f"doc.md: {label} detected on line(s) 2"], errors)
                    self.assertNotIn(sample, errors[0])

    def test_non_sensitive_near_misses_pass(self):
        for sample in NON_SENSITIVE_SAMPLES:
            with self.subTest(sample_index=NON_SENSITIVE_SAMPLES.index(sample)):
                self.assertEqual([], C.scan_privacy("doc.md", f"see {sample} here\n"))
                self.assertEqual([], C.scan_privacy("doc.md", f"{sample}\n"))

    def test_privacy_scan_redacts_every_pattern(self):
        lines = []
        expected = []
        for label, samples in SENSITIVE_SAMPLES.items():
            numbers = []
            for sample in samples:
                lines.append(sample)
                numbers.append(str(len(lines)))
            expected.append(f"doc.md: {label} detected on line(s) {', '.join(numbers)}")
        # The last line has no trailing LF and must still be scanned.
        errors = C.scan_privacy("doc.md", "\n".join(lines))
        self.assertEqual(expected, errors)
        report = "\n".join(errors)
        for sample in lines:
            self.assertNotIn(sample, report)

    def test_sensitive_patterns_detect_unicode_case_folds(self):
        for label, sample in FOLDED_SAMPLES.items():
            with self.subTest(label=label):
                # The ASCII-only regex alone misses the sample; the fold catches it.
                self.assertIsNone(C.SENSITIVE_PATTERNS[label].search(sample))
                errors = C.scan_privacy("doc.md", f"ok\nok\nsee {sample} here\n")
                self.assertEqual([f"doc.md: {label} detected on line(s) 3"], errors)
                self.assertNotIn(sample, errors[0])

    def test_account_detected_in_unicode_case_folds(self):
        self.assertIsNone(C.ACCOUNT_PATTERN.search(FOLDED_ACCOUNT))
        folded_url = REPO_URL.replace(ACCOUNT, FOLDED_ACCOUNT)
        for rel in ("doc.md", "LICENSE", *READMES):
            self.assertEqual(
                [account_error(rel, 2)], C.scan_privacy(rel, f"ok\nmaintained by {FOLDED_ACCOUNT}\n")
            )
        # The allowed forms stay case-sensitive, so folded variants are reported.
        self.assertEqual(
            [account_error("LICENSE", 1)],
            C.scan_privacy("LICENSE", f"{LICENSE_LINE.replace(ACCOUNT, FOLDED_ACCOUNT)}\n"),
        )
        for rel in READMES:
            self.assertEqual([account_error(rel, 1)], C.scan_privacy(rel, f"[repo]({folded_url})\n"))
            self.assertEqual(
                [account_error(rel, 1)],
                C.scan_privacy(rel, f"[repo]({REPO_URL}) by {FOLDED_ACCOUNT}\n"),
            )

    def test_project_numbers_detected_with_word_boundaries(self):
        for sample in PROJECT_SAMPLES:
            with self.subTest(sample_index=PROJECT_SAMPLES.index(sample)):
                for line in (f"{sample}\n", f"see {sample} here\n"):
                    errors = C.scan_privacy("doc.md", "ok\n" + line)
                    self.assertEqual([f"doc.md: {PROJECT_LABEL} detected on line(s) 2"], errors)
                    self.assertNotIn(sample, errors[0])

    def test_project_number_near_misses_pass(self):
        for sample in PROJECT_NEAR_MISSES:
            with self.subTest(sample_index=PROJECT_NEAR_MISSES.index(sample)):
                self.assertEqual([], C.scan_privacy("doc.md", f"{sample}\n"))
                self.assertEqual([], C.scan_privacy("doc.md", f"see {sample} here\n"))

    # Replaces only the guide read; every other file in FILES is read for real.
    def run_cli_with_guide_lines(self, rel, lines):
        self.assertIn(rel, C.FILES)
        guide = self.repo_text(rel)
        if not guide.endswith("\n"):
            guide += "\n"
        fixture = guide + "".join(f"{line}\n" for line in lines)
        real_read = C.read_no_follow
        guide_reads = []

        def read_with_guide_fixture(root, path, errors):
            if path == rel:
                guide_reads.append(path)
                return fixture
            return real_read(root, path, errors)

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(C, "read_no_follow", read_with_guide_fixture):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = C.main()
        self.assertEqual([rel], guide_reads)
        return status, stdout.getvalue(), stderr.getvalue(), len(C.split_lf_lines(guide))

    def test_guides_are_scanned_documents(self):
        for rel in GUIDES:
            self.assertIn(rel, C.FILES)
            self.assertIn(rel, C.DOCS)

    def test_cli_reports_project_numbers_in_guide_safely(self):
        lines = [f"ref {sample} here" for sample in (*PROJECT_SAMPLES, *PROJECT_NEAR_MISSES)]
        for rel in GUIDES:
            with self.subTest(rel=rel):
                status, stdout, stderr, offset = self.run_cli_with_guide_lines(rel, lines)
                hits = ", ".join(str(offset + n) for n in range(1, len(PROJECT_SAMPLES) + 1))
                self.assertEqual(1, status)
                self.assertEqual("", stdout)
                self.assertEqual(
                    f"FAIL: public file check found 1 problem(s):\n"
                    f"  - {rel}: {PROJECT_LABEL} detected on line(s) {hits}\n",
                    stderr,
                )
                for sample in (*PROJECT_SAMPLES, *PROJECT_NEAR_MISSES):
                    self.assertNotIn(sample, stderr)

    def test_cli_accepts_project_number_near_misses_in_guide(self):
        lines = [f"ref {sample} here" for sample in PROJECT_NEAR_MISSES]
        for rel in GUIDES:
            with self.subTest(rel=rel):
                status, stdout, stderr, _ = self.run_cli_with_guide_lines(rel, lines)
                self.assertEqual(0, status)
                self.assertEqual("", stderr)
                self.assertEqual(
                    f"OK: public file check passed ({len(C.FILES)} files scanned, template valid)\n", stdout
                )

    def test_test_source_has_no_sensitive_literals(self):
        rel = "tests/check_public_files_test.py"
        text = self.repo_text(rel)
        self.assertNotIn(ACCOUNT, text)
        self.assertIsNone(re.search(r"\bP\d{3}\b", text, re.ASCII | re.IGNORECASE))
        self.assertEqual([], C.scan_privacy(rel, text))

    # --- agent skill -----------------------------------------------------------

    # Splits the repository skill into its frontmatter (with both --- lines)
    # and its body.
    def skill_parts(self):
        text = self.repo_text(SKILL)
        end = text.index("\n---\n") + len("\n---\n")
        return text[:end], text[end:]

    def test_skill_is_a_scanned_public_document(self):
        self.assertEqual(SKILL, C.SKILL)
        self.assertIn(SKILL, C.FILES)
        self.assertIn(SKILL, C.DOCS)
        self.assertIn("tools/codex_temp_gate.py", C.FILES)
        self.assertIn("tests/codex_temp_gate_test.py", C.FILES)
        self.assertIn("tools/review_claude_code.py", C.FILES)
        self.assertIn("tests/claude_code_review_test.py", C.FILES)
        self.assertIn("tools/review_html.py", C.FILES)
        self.assertIn("tests/review_html_test.py", C.FILES)
        self.assertIn("tools/generate_antigravity.py", C.FILES)
        self.assertIn("tools/install_antigravity.py", C.FILES)
        self.assertIn("tests/generate_antigravity_test.py", C.FILES)
        self.assertIn("docs/configurator.html", C.FILES)
        self.assertIn("tests/configurator_test.py", C.FILES)
        self.assertIn("tools/configure.py", C.FILES)
        self.assertIn("tools/configure.html", C.FILES)
        self.assertIn("tests/configure_test.py", C.FILES)
        self.assertIn("tests/cli_runner.py", C.FILES)
        self.assertIn("tools/inspect_local.py", C.FILES)
        self.assertIn("tests/inspect_local_test.py", C.FILES)
        self.assertIn("tools/doctor.py", C.FILES)
        self.assertIn("tools/doctor_rules.py", C.FILES)
        self.assertIn("tests/doctor_test.py", C.FILES)
        for path in ("tools/generate_hermes.py", "tools/hermes_gate.py", "tools/install_hermes.py",
                     "tests/generate_hermes_test.py"):
            self.assertIn(path, C.FILES)
        self.assertIn(".gitattributes", C.FILES)
        self.assertIn("tools/suggest.py", C.FILES)
        self.assertIn("tests/suggest_test.py", C.FILES)
        self.assertEqual(74, len(set(C.FILES)))
        self.assertEqual(74, len(C.FILES))

    def test_first_setup_guidance(self):
        front, body = self.skill_parts()
        description = front.split("description: ", 1)[1].splitlines()[0]
        for item in ("first-time", "Codex", "Claude Code", "Antigravity", "Hermes"):
            self.assertIn(item, description)
        guide = C.prose(body)
        for phrase in ("Inherit existing rules and tools by default", "Skip the full reference and guides",
                       "one round of 2–3 plain-language questions", "~/.config/agent-permission/agent-permission.toml",
                       "`--draft-stdin`", "skip the wizard", "previewed, written, loaded and verified"):
            self.assertIn(phrase, guide)
        self.assertLess(guide.index("3–5 plain-language sentences"), guide.index("show the full diff of"))
        self.assertLess(guide.index(C.STARTER), guide.index(C.POLICY))

    def test_repository_skill_passes(self):
        self.assertEqual([], C.check_skill(self.repo_text(SKILL)))

    def test_skill_frontmatter_minimal_valid(self):
        self.assertEqual([], C.check_skill_frontmatter(skill_doc()))

    def test_skill_frontmatter_structure_rejected(self):
        for text, message in (
            (SKILL_FRONT + "\n# Skill\n", "must start with a --- line"),
            ("\n" + skill_doc(), "must start with a --- line"),
            ("﻿" + skill_doc(), "must start with a --- line"),
            (skill_doc().replace("\n", "\r\n"), "must start with a --- line"),
            ("---\n" + SKILL_FRONT + "# Skill\n", "is not closed by a --- line"),
        ):
            with self.subTest(message=message, text_index=len(text)):
                self.assertIn(front_error(message), C.check_skill_frontmatter(text))

    def test_skill_frontmatter_keys_fail_closed(self):
        for front, message in (
            (SKILL_FRONT + "name: agent-permission\n", "key name is duplicated"),
            (SKILL_FRONT + f"description: {SKILL_DESCRIPTION}\n", "key description is duplicated"),
            (SKILL_FRONT + "license: MIT\n", "has an unknown key"),
            (SKILL_FRONT + "metadata: extra\n", "has an unknown key"),
            (SKILL_FRONT + "x-extension: extra\n", "has an unknown key"),
            (f"description: {SKILL_DESCRIPTION}\n", "missing key name"),
            ("name: agent-permission\n", "missing key description"),
            (f"name: agent-permissions\ndescription: {SKILL_DESCRIPTION}\n", "name must be agent-permission"),
            (f"name: Agent-Permission\ndescription: {SKILL_DESCRIPTION}\n", "name must be agent-permission"),
            (f"name:\ndescription: {SKILL_DESCRIPTION}\n", "name must be nonempty"),
            ("name: agent-permission\ndescription:   \n", "description must be nonempty"),
        ):
            with self.subTest(message=message, front=front):
                self.assertIn(front_error(message), C.check_skill_frontmatter(skill_doc(front)))

    def test_skill_frontmatter_rejects_non_plain_lines(self):
        description = f"description: {SKILL_DESCRIPTION}\n"
        for front, line in (
            ('name: "agent-permission"\n' + description, 1),
            ("name: 'agent-permission'\n" + description, 1),
            ("name: agent-permission # note\n" + description, 1),
            ("Name: agent-permission\n" + description, 1),
            ("  name: agent-permission\n" + description, 1),
            ("name:agent-permission\n" + description, 1),
            ("name: agent-permission\ndescription: >\n  folded text\n", 2),
            ("name: agent-permission\ndescription: |\n  block text\n", 2),
            ("name: agent-permission\ndescription: [a, b]\n", 2),
            ("name: agent-permission\ndescription: Loosen: tighten AI coding agent permissions\n", 2),
            ("name: agent-permission\n" + description + "  nested: value\n", 3),
            ("name: agent-permission\n\n" + description, 2),
        ):
            with self.subTest(front=front):
                self.assertIn(
                    front_error(f"line {line} is not a plain top-level key: value pair"),
                    C.check_skill_frontmatter(skill_doc(front)),
                )

    def test_skill_frontmatter_diagnostics_omit_values(self):
        for front in (
            SKILL_FRONT + "name: secret_marker_value\n",
            SKILL_FRONT + "secret_marker_key: value\n",
            f"name: secret_marker_name\ndescription: {SKILL_DESCRIPTION}\n",
            'name: "secret_marker_quoted"\n',
        ):
            errors = C.check_skill_frontmatter(skill_doc(front))
            self.assertTrue(errors, front)
            for error in errors:
                self.assertNotIn("secret_marker", error)

    def test_skill_description_triggers_required(self):
        self.assertEqual(set(SKILL_TRIGGER_EDITS), set(C.SKILL_TRIGGERS))
        for label, (old, new) in SKILL_TRIGGER_EDITS.items():
            self.assertIn(old, SKILL_DESCRIPTION)
            front = SKILL_FRONT.replace(old, new, 1)
            self.assertIn(
                front_error(f"description must trigger on: {label}"),
                C.check_skill_frontmatter(skill_doc(front)),
            )

    def test_skill_required_wording_enforced(self):
        self.assertEqual(SKILL_REQUIRED_LABELS, set(C.SKILL_REQUIRED))
        head, body = self.skill_parts()
        prose = C.prose(body)
        for label, regex in C.SKILL_REQUIRED.items():
            with self.subTest(label=label):
                self.assertIsNotNone(regex.search(prose), label)
                edited = head + regex.sub("removed", prose) + "\n"
                self.assertIn(f"{SKILL}: missing skill guidance: {label}", C.check_skill(edited))

    def test_skill_required_wording_is_checked_in_body_only(self):
        head, _ = self.skill_parts()
        errors = C.check_skill(head + "\n# Skill\n")
        for label in SKILL_REQUIRED_LABELS:
            self.assertIn(f"{SKILL}: missing skill guidance: {label}", errors)
        for target in SKILL_LINK_TARGETS:
            self.assertIn(f"{SKILL}: missing relative link to {target}", errors)

    def skill_fragment(self, body):
        head, _ = self.skill_parts()
        return head + "\n# Skill\n" + body

    def test_skill_literal_target_list_rejected(self):
        text = self.repo_text(SKILL)
        self.assertEqual([], C.check_skill(text))
        for form, template in SKILL_LITERAL_TARGET_FORMS.items():
            for sample in SKILL_LITERAL_TARGET_SAMPLES:
                with self.subTest(form=form, sample=sample):
                    errors = C.check_skill(text + template.format(sample))
                    self.assertIn(SKILL_LITERAL_TARGET_ERROR, errors)

    def test_skill_legacy_or_incomplete_invocation_reported(self):
        for fragment in SKILL_BAD_INVOCATIONS:
            with self.subTest(fragment=fragment):
                errors = C.check_skill(self.skill_fragment(fragment))
                self.assertIn(f"{SKILL}: missing skill guidance: {SKILL_INVOCATION}", errors)

    def test_skill_without_read_only_re_preview_reported(self):
        errors = C.check_skill(self.skill_fragment("".join(SKILL_NO_REPREVIEW)))
        self.assertIn(f"{SKILL}: missing skill guidance: {SKILL_REPREVIEW}", errors)
        for fragment in SKILL_NO_REPREVIEW:
            with self.subTest(fragment=fragment):
                errors = C.check_skill(self.skill_fragment(fragment))
                self.assertIn(f"{SKILL}: missing skill guidance: {SKILL_REPREVIEW}", errors)

    def test_skill_literal_target_reported_apart_from_required_prose(self):
        text = self.repo_text(SKILL)
        for form, template in SKILL_LITERAL_TARGET_FORMS.items():
            for sample in SKILL_LITERAL_TARGET_SAMPLES:
                with self.subTest(form=form, sample=sample):
                    self.assertEqual(
                        [SKILL_LITERAL_TARGET_ERROR], C.check_skill(text + template.format(sample))
                    )

    def test_skill_target_placeholders_and_other_flags_accepted(self):
        text = self.repo_text(SKILL)
        for sample in SKILL_TARGET_ACCEPTED_SAMPLES:
            with self.subTest(sample=sample):
                self.assertEqual([], C.check_skill(text + f"Run `sync.py {sample}`.\n"))

    def test_skill_sync_clause_mutations_reported(self):
        self.assertEqual(set(SKILL_SYNC_LABELS), {label for _, _, label in SKILL_SYNC_MUTATIONS})
        head, body = self.skill_parts()
        prose = C.prose(body)
        for old, new, label in SKILL_SYNC_MUTATIONS:
            with self.subTest(old=old, new=new):
                self.assertIn(old, prose)
                edited = head + prose.replace(old, new) + "\n"
                self.assertIn(f"{SKILL}: missing skill guidance: {label}", C.check_skill(edited))

    def test_skill_weakened_approval_and_disclosure_rejected(self):
        head, body = self.skill_parts()
        for old, new, label in (
            ("direct, on-the-spot approval of the exact diff", "approval of the diff",
             "direct on-the-spot approval of the exact diff"),
            ("full diff of `agent-permission.toml`, not a summary", "summary of the change",
             "full diff, not a summary"),
            ("never write", "may write",
             "nothing persisted or sent externally unless explicitly requested"),
            ("go in the current conversation", "go in the commit message",
             "disclosure boundary in the current conversation"),
            ("There is no workaround", "Find a workaround", "refusal stops with no workaround"),
            ("get fresh approval", "keep going", "scope or diff change needs fresh approval"),
        ):
            with self.subTest(label=label):
                prose = C.prose(body)
                self.assertIn(old, prose)
                edited = head + prose.replace(old, new) + "\n"
                self.assertIn(f"{SKILL}: missing skill guidance: {label}", C.check_skill(edited))

    def test_skill_relative_links_required(self):
        head, body = self.skill_parts()
        for target in SKILL_LINK_TARGETS:
            with self.subTest(target=target):
                dest = "](" + "../../" + target
                self.assertIn(dest, body)
                edited = head + body.replace(dest, "](https://example.org/" + target)
                self.assertIn(f"{SKILL}: missing relative link to {target}", C.check_skill(edited))

    def test_skill_forbidden_wording_rejected(self):
        self.assertEqual(set(SKILL_FORBIDDEN_SAMPLES), set(C.SKILL_FORBIDDEN))
        text = self.repo_text(SKILL)
        for label, samples in SKILL_FORBIDDEN_SAMPLES.items():
            for sample in samples:
                with self.subTest(label=label, sample=sample):
                    self.assertIn(
                        f"{SKILL}: forbidden skill wording: {label}", C.check_skill(text + sample + "\n")
                    )
        # Forbidden wording in the description is rejected too.
        front = SKILL_FRONT.replace("existing permissions.", "existing MCP permissions.")
        self.assertIn(f"{SKILL}: forbidden skill wording: MCP", C.check_skill(skill_doc(front)))

    def test_skill_near_miss_wording_accepted(self):
        text = self.repo_text(SKILL)
        for sample in SKILL_ACCEPTED_SAMPLES:
            with self.subTest(sample=sample):
                self.assertEqual([], C.check_skill(text + sample + "\n"))

    def test_skill_line_limit(self):
        text = self.repo_text(SKILL)
        count = len(C.split_lf_lines(text))
        self.assertLess(count, 150)
        self.assertEqual([], C.check_skill(text + "\n" * (149 - count)))
        self.assertIn(f"{SKILL}: must stay under 150 lines", C.check_skill(text + "\n" * (150 - count)))

    def test_skill_checked_through_guidance(self):
        contents = self.doc_contents()
        self.assertIn(SKILL, contents)
        contents[SKILL] = contents[SKILL].replace("name: agent-permission\n", "name: other\n", 1)
        self.assertIn(front_error("name must be agent-permission"), C.check_guidance(contents))
        self.assertEqual([], C.check_guidance({SKILL: self.repo_text(SKILL)}))

    def test_readmes_link_the_skill_once(self):
        for rel in READMES:
            with self.subTest(rel=rel):
                lines = [line for line in self.repo_text(rel).splitlines() if SKILL_LINK in line]
                self.assertEqual(1, len(lines))
                self.assertTrue(lines[0].startswith("- "), lines[0])
                self.assertIn("agent skill link", C.REQUIRED[rel])


if __name__ == "__main__":
    unittest.main()
