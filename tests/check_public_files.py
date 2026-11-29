#!/usr/bin/env python3
"""Smoke check for public files: privacy scan plus template schema validation.

Usage: python3 tests/check_public_files.py
Uses only the Python standard library (3.11 or newer, for tomllib). Never
prints matched text, document values, or parser excerpts; only file names,
line numbers, and field names. Importable as a library (see
tests/check_public_files_test.py); the CLI runs only when this file is
executed directly.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("check_public_files.py requires Python 3.11 or newer (tomllib)")

import datetime as dt
import os
import re
import stat
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = "templates/agent-permission.example.toml"
POLICY = "policy/POLICY.md"
RULE_BLOCK = "templates/rule_block.md"
LICENSE = "LICENSE"
READMES = ("README.md", "README.zh-CN.md")

FILES = (
    ".gitignore",
    *READMES,
    LICENSE,
    POLICY,
    TEMPLATE,
    RULE_BLOCK,
    "docs/threat_model.md",
    "docs/adapters_codex.md",
    "docs/adapters_claude_code.md",
    "tools/generate_codex.py",
    "tools/install_codex.py",
    "tools/generate_claude_code.py",
    "tools/install_claude_code.py",
    "tests/check_public_files.py",
    "tests/check_public_files_test.py",
    "tests/generate_codex_test.py",
    "tests/generate_claude_code_test.py",
    "tests/autonomy_revision_test.py",
)

# ASCII-only scanning: \s, \w, \d and \b match ASCII characters only, and
# regex case folding applies to ASCII letters only. folded_search adds the
# Unicode case folds (U+017F long s folds to s) by rescanning line.casefold().
_SCAN = re.ASCII | re.IGNORECASE

# Banned literals are written as split character classes or escapes (\x40 is
# the at sign) so that a raw grep for the literal does not find this script.
# Labels avoid the literals too. Generic examples such as ~/project are allowed;
# only concrete absolute home paths are rejected.
SENSITIVE_PATTERNS = {
    "macOS home path": re.compile(r"/U[s]ers/[^/\s]+", _SCAN),
    "Linux home path": re.compile(r"/h[o]me/[^/\s]+", _SCAN),
    "Windows home path": re.compile(r"[A-Za-z]:\\+U[s]ers\\+[^\\\s]+", _SCAN),
    "email address": re.compile(
        r"[A-Za-z0-9._%+-]+\x40[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}", _SCAN
    ),
    "webmail provider mention": re.compile(r"\x40?gm[a]il", _SCAN),
    "personal name (S)": re.compile(r"Si[l]un", _SCAN),
    "personal name (J)": re.compile(r"Ja[s]on", _SCAN),
    "private persona file mention": re.compile(r"\bSO[U]L\b|so[u]l\.md", _SCAN),
    "UUID-style session or task ID": re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", _SCAN
    ),
    "session ID": re.compile(r"\bse[s]s(?:ion)?[_-][A-Za-z0-9]{12,}\b", _SCAN),
    "explicit session marker": re.compile(r"\x40se[s]sion:", _SCAN),
    "task ID": re.compile(r"\bt[a]sk[_-][A-Za-z0-9]{12,}\b", _SCAN),
    "short task ID": re.compile(r"\b[t]_[0-9a-f]{8}\b", _SCAN),
    "local hash ID": re.compile(r"\blo[c]al-[0-9a-f]{64}\b", _SCAN),
}

# The repository account may appear only as the exact LICENSE copyright line
# and as the exact canonical Markdown link destination in the two readmes.
# Split so this script never contains the account verbatim.
ACCOUNT = "csl" + "1997"
ACCOUNT_PATTERN = re.compile(re.escape(ACCOUNT), _SCAN)
ACCOUNT_LABEL = "repository account"
REPO_URL = f"https://github.com/{ACCOUNT}/agent-permission-kit"
REPO_LINK_DESTINATION = f"]({REPO_URL})"
LICENSE_COPYRIGHT = f"Copyright (c) 2026 {ACCOUNT}"

DANGEROUS_CATEGORIES = ("delete_non_temp", "git_push", "external_message", "payment")
RULE_KEYS = ("command_prefixes", "paths", "domains", "tools", "categories")
MATCHER_KEYS = ("command_prefixes", "paths", "domains", "tools")
CATEGORY_KEYS = ("description", "matchers")
CATEGORY_ID = re.compile(r"[a-z][a-z0-9_]*", re.ASCII)
LEARNED_KEYS = ("argv", "match", "expires")
LEARNED_MATCHES = ("exact", "prefix")
MERGE_KEY = "<<"
MALFORMED = "malformed TOML"

# A time-of-day literal outside strings and comments, with its optional
# offset consumed so offset digits are never rescanned as a time. Seconds are
# optional here only so that their absence can be reported.
TIME_LITERAL = re.compile(
    r"(?<![0-9])([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]+)?)?"
    r"(?:[Zz]|([+-])(?:([0-9]{2}):([0-9]{2}))?)?",
    re.ASCII,
)

# Text shared verbatim (after whitespace normalization) by POLICY.md and
# rule_block.md.
SHARED_START = "<!-- shared:native-prompts:start -->"
SHARED_END = "<!-- shared:native-prompts:end -->"

# Focused wording checks: label => pattern, required in each listed file.
GUIDANCE = {
    "missing or invalid expiry is ignored and noted in the task report": re.compile(
        r"missing or invalid\b[^.]*\bexpir[^.]*\bignored\b[^.]*\btask report",
        re.ASCII | re.IGNORECASE | re.DOTALL | re.MULTILINE,
    ),
    "an expired learned rule is treated as absent": re.compile(
        r"now\s*(?:#\s*)?>=\s*(?:#\s*)?`?expires`?[^.]*\babsent\b",
        re.ASCII | re.IGNORECASE | re.DOTALL | re.MULTILINE,
    ),
}
GUIDANCE_FILES = (POLICY, TEMPLATE)

# Rule-block sentences: label => exact sentence, compared after whitespace
# normalization.
RULE_BLOCK_GUIDANCE = {
    "never suggest an override for a denied or refused action": (
        "Never suggest an override for a denied or refused action."
    ),
    "out-of-workspace paths and unlisted hosts can still require an ask "
    "independently of always_allow and full mode": (
        "Out-of-workspace path and unlisted host checks are independent of "
        "`always_allow` and `full` mode and can still yield `ask`."
    ),
}

# ASCII whitespace for word splitting; stripping also removes NUL.
_ASCII_SPACE = re.compile(r"[ \t\n\v\f\r]+")
_ASCII_STRIP = " \t\n\v\f\r\x00"


def split_lf_lines(text):
    """Splits on LF only, keeping each LF; no empty trailing line."""
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def strip_line_ending(line):
    """Removes one trailing CRLF, LF or CR."""
    for ending in ("\r\n", "\n", "\r"):
        if line.endswith(ending):
            return line[: -len(ending)]
    return line


def normalize_space(text):
    """Joins the ASCII-whitespace-separated words with single spaces."""
    return " ".join(word for word in _ASCII_SPACE.split(text) if word)


# Rejects a symlink at any path component under root, not only the file itself.
def symlinked_component(root, rel):
    path = root
    for part in rel.split("/"):
        path = os.path.join(path, part)
        if os.path.islink(path):
            return True
    return False


def read_no_follow(root, rel, errors):
    if symlinked_component(root, rel):
        errors.append(f"{rel}: path contains a symlink (not followed)")
        return None
    path = os.path.join(root, *rel.split("/"))
    try:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            errors.append(f"{rel}: missing")
            return None
        if not stat.S_ISREG(info.st_mode):
            errors.append(f"{rel}: not a regular file")
            return None
        flags = os.O_RDONLY
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):
            flags |= getattr(os, name, 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            # Re-check the opened descriptor in case the path was swapped.
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                errors.append(f"{rel}: not a regular file")
                return None
            data = handle.read()
    except OSError as exc:
        errors.append(f"{rel}: unreadable ({type(exc).__name__})")
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        errors.append(f"{rel}: invalid UTF-8")
        return None


def nonempty_string(value):
    return isinstance(value, str) and value.strip(_ASCII_STRIP) != ""


def string_list(value):
    return isinstance(value, list) and all(nonempty_string(v) for v in value)


def argv_list(value):
    return isinstance(value, list) and all(
        isinstance(argv, list) and argv and string_list(argv) for argv in value
    )


# Booleans are ints in Python but are not accepted as integers here.
def positive_integer(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def dig_field(data, path):
    node = data
    for key in path:
        if not (isinstance(node, dict) and key in node):
            return False, None
        node = node[key]
    return True, node


def _skip_string(text, i):
    """Returns the index just past the TOML string starting at text[i]."""
    quote = text[i]
    n = len(text)
    if text.startswith(quote * 3, i):
        j = i + 3
        while j < n:
            if quote == '"' and text[j] == "\\":
                j += 2
            elif text.startswith(quote * 3, j):
                # Up to two extra quotes before the delimiter belong to the content.
                j += 3
                extra = 0
                while extra < 2 and j < n and text[j] == quote:
                    j += 1
                    extra += 1
                return j
            else:
                j += 1
        return n
    j = i + 1
    while j < n:
        char = text[j]
        if quote == '"' and char == "\\":
            j += 2
        elif char == quote:
            return j + 1
        elif char == "\n":
            return j
        else:
            j += 1
    return n


def code_segments(text):
    """Splits TOML text into the runs outside comments and strings."""
    segments = []
    start = i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if char == "#":
            segments.append(text[start:i])
            end = text.find("\n", i)
            i = start = n if end < 0 else end
        elif char in "\"'":
            segments.append(text[start:i])
            i = start = _skip_string(text, i)
        else:
            i += 1
    segments.append(text[start:])
    return segments


# Checks time-of-day literals in the raw text before tomllib sees them, since
# newer parsers accept omitted seconds and older ones may normalize offsets.
# Outside strings and comments a colon appears only in times. Requires
# explicit seconds and in-range hour, minute, second and offset fields.
def datetime_literals_valid(text):
    for segment in code_segments(text):
        for match in TIME_LITERAL.finditer(segment):
            hour, minute, second, sign, offset_hour, offset_minute = match.groups()
            if second is None:
                return False
            if int(hour) > 23 or int(minute) > 59 or int(second) > 59:
                return False
            if sign is not None:
                if offset_hour is None or int(offset_hour) > 23 or int(offset_minute) > 59:
                    return False
    return True


# Recursively reports any << key, whatever its quoting. Reports no values.
def check_merge_keys(node, errors):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == MERGE_KEY:
                errors.append(f"{TEMPLATE}: merge key (<<) is not allowed")
            else:
                check_merge_keys(value, errors)
    elif isinstance(node, list):
        for child in node:
            check_merge_keys(child, errors)


# Returns the top-level table, or None after recording a problem. Duplicate
# keys, aliases, tags and non-string keys are grammar errors in TOML and are
# reported as a sanitized malformed diagnostic, never the parser message.
def load_template(text, errors):
    if not datetime_literals_valid(text):
        errors.append(f"{TEMPLATE}: {MALFORMED}")
        return None
    try:
        data = tomllib.loads(text)
    except (ValueError, RecursionError):
        errors.append(f"{TEMPLATE}: {MALFORMED}")
        return None
    if not data:
        errors.append(f"{TEMPLATE}: empty document")
        return None
    merge_errors = []
    check_merge_keys(data, merge_errors)
    if merge_errors:
        errors.extend(merge_errors)
        return None
    return data


LIST_MSG = "must be a list of nonempty strings"


def _rule_check(section, key):
    if key == "command_prefixes":
        return ((section, key), "must be a list of nonempty argv string lists", lambda v, _: argv_list(v))
    return ((section, key), LIST_MSG, lambda v, _: string_list(v))


# Each check: field path, failure message, predicate(value, whole document).
FIELD_CHECKS = (
    (("mode",), "must default to normal", lambda v, _: v == "normal"),
    (
        ("workspaces",),
        "must be a nonempty list of nonempty strings",
        lambda v, _: string_list(v) and len(v) > 0,
    ),
    (("temp_file_patterns",), LIST_MSG, lambda v, _: string_list(v)),
    (("network", "allowed_domains"), LIST_MSG, lambda v, _: string_list(v)),
    *(_rule_check(section, key) for section in ("always_allow", "always_deny") for key in RULE_KEYS),
    (("learning", "enabled"), "must default to false", lambda v, _: v is False),
    # Dangerous categories are excluded automatically; opt-in removes that
    # automatic exclusion, so the template must not opt in to anything.
    (
        ("learning", "categories_opt_in"),
        "must default to an empty list",
        lambda v, _: isinstance(v, list) and not v,
    ),
    # Additive extra exclusions; dangerous categories need not be repeated.
    (("learning", "categories_excluded"), LIST_MSG, lambda v, _: string_list(v)),
    (
        ("learning", "suggestion_ttl_days"),
        "must be a positive integer",
        lambda v, _: positive_integer(v),
    ),
    (("approval_timeout_seconds",), "must be a positive integer", lambda v, _: positive_integer(v)),
    (("notify", "on_timeout"), "must default to true", lambda v, _: v is True),
)


# Matches the line as is first, then its Unicode case fold with the same regex,
# so non-ASCII case equivalents are caught without narrowing the plain match.
def folded_search(regex, line):
    return bool(regex.search(line) or regex.search(line.casefold()))


def scan_privacy(rel, text):
    errors = []
    lines = split_lf_lines(text)
    for label, regex in SENSITIVE_PATTERNS.items():
        hits = [n for n, line in enumerate(lines, 1) if folded_search(regex, line)]
        if hits:
            errors.append(f"{rel}: {label} detected on line(s) {', '.join(map(str, hits))}")
    hits = [n for n, line in enumerate(lines, 1) if account_line(rel, line)]
    if hits:
        errors.append(f"{rel}: {ACCOUNT_LABEL} detected on line(s) {', '.join(map(str, hits))}")
    return errors


# True when a line mentions the account outside its single allowed form. The
# allowed forms are compared case-sensitively before any case folding.
def account_line(rel, line):
    if not folded_search(ACCOUNT_PATTERN, line):
        return False
    if rel == LICENSE:
        return strip_line_ending(line) != LICENSE_COPYRIGHT
    if rel in READMES:
        return folded_search(ACCOUNT_PATTERN, line.replace(REPO_LINK_DESTINATION, ""))
    return True


def check_matchers(name, matchers, custom, errors):
    if not (isinstance(matchers, dict) and all(key in MATCHER_KEYS for key in matchers)):
        errors.append(f"{TEMPLATE}: {name}.matchers must be a mapping of {', '.join(MATCHER_KEYS)}")
        return
    for key, value in matchers.items():
        if key == "command_prefixes":
            if not argv_list(value):
                errors.append(
                    f"{TEMPLATE}: {name}.matchers.{key} must be a list of nonempty argv string lists"
                )
        elif not string_list(value):
            errors.append(f"{TEMPLATE}: {name}.matchers.{key} {LIST_MSG}")
    if custom and not any(isinstance(v, list) and v for v in matchers.values()):
        errors.append(
            f"{TEMPLATE}: {name}.matchers must contain at least one selector (custom category)"
        )


# dangerous_categories: ID => {description, matchers}. Built-ins keep their
# textual definitions and may have empty matchers; customs need a matcher.
# Custom IDs are never echoed; diagnostics name them by entry index.
def check_categories(data, errors):
    if "dangerous_categories" not in data:
        errors.append(f"{TEMPLATE}: missing field dangerous_categories")
        return
    categories = data["dangerous_categories"]
    if not isinstance(categories, dict):
        errors.append(
            f"{TEMPLATE}: dangerous_categories must be a mapping of category IDs to "
            "{description, matchers}"
        )
        return
    for category_id in DANGEROUS_CATEGORIES:
        if category_id not in categories:
            errors.append(f"{TEMPLATE}: dangerous_categories missing built-in category {category_id}")
    for i, (category_id, entry) in enumerate(categories.items()):
        if not (isinstance(category_id, str) and CATEGORY_ID.fullmatch(category_id)):
            errors.append(
                f"{TEMPLATE}: dangerous_categories has an invalid category ID "
                "(use lowercase letters, digits and underscores)"
            )
            continue
        builtin = category_id in DANGEROUS_CATEGORIES
        name = f"dangerous_categories.{category_id}" if builtin else f"dangerous_categories[custom entry {i}]"
        if not (isinstance(entry, dict) and all(key in CATEGORY_KEYS for key in entry)):
            errors.append(f"{TEMPLATE}: {name} must be a mapping with only description and matchers")
            continue
        for key in CATEGORY_KEYS:
            if key not in entry:
                errors.append(f"{TEMPLATE}: {name} missing field {key}")
        if "description" in entry and not nonempty_string(entry["description"]):
            errors.append(f"{TEMPLATE}: {name}.description must be a nonempty string")
        if "matchers" in entry:
            check_matchers(name, entry["matchers"], not builtin, errors)


# Returns a problem description for an expires value, or None when valid.
# Requires a native TOML offset date-time; calendar, time-of-day and offset
# ranges are enforced by datetime_literals_valid and tomllib.
def expires_problem(value):
    if isinstance(value, dt.datetime):
        offset = value.utcoffset()
        if offset is None:
            return "must end with Z or a +HH:MM/-HH:MM offset"
        if abs(offset) >= dt.timedelta(hours=24) or offset % dt.timedelta(minutes=1):
            return "has an invalid offset"
        return None
    if isinstance(value, (dt.date, dt.time)):
        return "must be an ISO 8601 timestamp with seconds (YYYY-MM-DDTHH:MM:SS)"
    return "must be an unquoted TOML offset date-time"


# learned_rules: owner-applied list of {argv, match (optional), expires}.
def check_learned_rules(data, errors):
    if "learned_rules" not in data:
        errors.append(f"{TEMPLATE}: missing field learned_rules")
        return
    rules = data["learned_rules"]
    if not isinstance(rules, list):
        errors.append(f"{TEMPLATE}: learned_rules must be a list")
        return
    for i, rule in enumerate(rules):
        name = f"learned_rules[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{TEMPLATE}: {name} must be a mapping")
            continue
        if not all(key in LEARNED_KEYS for key in rule):
            errors.append(f"{TEMPLATE}: {name} has unknown field(s)")
        if "argv" not in rule:
            errors.append(f"{TEMPLATE}: {name} missing field argv")
        elif not (string_list(rule["argv"]) and rule["argv"]):
            errors.append(f"{TEMPLATE}: {name}.argv must be a nonempty list of nonempty strings")
        if "match" in rule and not (isinstance(rule["match"], str) and rule["match"] in LEARNED_MATCHES):
            errors.append(f"{TEMPLATE}: {name}.match must be exact or prefix when present")
        if "expires" not in rule:
            errors.append(f"{TEMPLATE}: {name} missing field expires")
        else:
            problem = expires_problem(rule["expires"])
            if problem:
                errors.append(f"{TEMPLATE}: {name}.expires {problem}")


# Validates template text and returns a list of error strings.
def validate_template(text):
    errors = []
    data = load_template(text, errors)
    if data is None:
        return errors
    for path, message, valid in FIELD_CHECKS:
        found, value = dig_field(data, path)
        name = ".".join(path)
        if not found:
            errors.append(f"{TEMPLATE}: missing field {name}")
        elif not valid(value, data):
            errors.append(f"{TEMPLATE}: {name} {message}")
    check_categories(data, errors)
    check_learned_rules(data, errors)
    return errors


def shared_block(text):
    start = text.find(SHARED_START)
    if start < 0:
        return None
    finish = text.find(SHARED_END, start)
    if finish < 0:
        return None
    return normalize_space(text[start + len(SHARED_START) : finish])


# Checks required wording given a dict of relative path => text.
def check_guidance(contents):
    errors = []
    for rel in GUIDANCE_FILES:
        text = contents.get(rel)
        if text is None:
            continue
        for label, regex in GUIDANCE.items():
            if not regex.search(text):
                errors.append(f"{rel}: missing guidance: {label}")
    text = contents.get(RULE_BLOCK)
    if text is not None:
        normalized = normalize_space(text)
        for label, sentence in RULE_BLOCK_GUIDANCE.items():
            if sentence not in normalized:
                errors.append(f"{RULE_BLOCK}: missing guidance: {label}")
    blocks = []
    for rel in (POLICY, RULE_BLOCK):
        if contents.get(rel) is None:
            blocks.append(None)
            continue
        block = shared_block(contents[rel])
        if block is None:
            errors.append(f"{rel}: missing shared native-prompt block")
        blocks.append(block)
    if all(block is not None for block in blocks) and len(set(blocks)) > 1:
        errors.append(f"{POLICY} and {RULE_BLOCK}: shared native-prompt block wording differs")
    return errors


# Returns (errors, number of files scanned).
def run(root=ROOT):
    errors = []
    contents = {}
    for rel in FILES:
        text = read_no_follow(root, rel, errors)
        if text is not None:
            contents[rel] = text
    for rel, text in contents.items():
        errors.extend(scan_privacy(rel, text))
    if contents.get(TEMPLATE) is not None:
        errors.extend(validate_template(contents[TEMPLATE]))
    errors.extend(check_guidance(contents))
    return errors, len(contents)


def main():
    errors, count = run()
    if not errors:
        print(f"OK: public file check passed ({count} files scanned, template valid)")
        return 0
    print(f"FAIL: public file check found {len(errors)} problem(s):", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
