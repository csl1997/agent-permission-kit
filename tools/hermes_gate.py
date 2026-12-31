#!/usr/bin/env python3
"""Offline Hermes pre_tool_call hook. Only static decisions go to stdout."""

import sys

sys.dont_write_bytecode = True
import hashlib
import json
import os
import re
import shlex
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402

POLICY_NAME = "agent-permission-kit.hermes.policy.json"
POLICY_REL = ".hermes/agent-hooks/" + POLICY_NAME
LOAD_ERROR = "Agent Permission Kit policy could not be loaded (fail-closed)."
INVALID = "Agent Permission Kit could not safely classify this request."
BLOCKED = "Agent Permission Kit blocked this operation."
ACTIONS = ("deny", "allow", "ask")
WORD = re.compile(r"[\w./:@+-]+")
PRIVATE_OPTION = re.compile(r"(?i)^-+(?:password|passwd|secret|token|api[-_]?key|access[-_]?token|authorization|cookie)$")
MCP_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
PATCH_HEADER = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to):[ \t]*(.+)$", re.MULTILINE)
SHELL_LITERAL = re.compile(r"""\\.|'[^']*'|"(?:[^"\\]|\\.)*" """, re.VERBOSE | re.DOTALL)
# shlex strips quotes and escapes. Preserve literal operators using characters
# rejected in the original input, then restore them in argument tokens.
MASK = str.maketrans(";&|()\n", "\x01\x02\x03\x04\x05\x06")
UNMASK = {v: k for k, v in MASK.items()}


def valid_tool(name):
    if not isinstance(name, str) or not name.startswith("mcp_"):
        return False
    server, sep, tool = name[4:].partition("_")
    if not sep or not MCP_PART.fullmatch(server):
        return False
    if tool.endswith("_*"):
        return bool(MCP_PART.fullmatch(tool[:-2]))
    return tool == "*" or bool(MCP_PART.fullmatch(tool))


def valid_prefix(argv):
    return bool(argv) and all(isinstance(t, str) and WORD.fullmatch(t) and not PRIVATE_OPTION.fullmatch(t)
                              and "://" not in t for t in argv)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def invalid_constant(_):
    raise ValueError


def decode(raw):
    if not raw or len(raw) > C.MAX_RULES:
        raise ValueError
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_constant)


def parse_policy(raw):
    policy = decode(raw)
    if (not isinstance(policy, dict) or set(policy) != {"schema_version", "mode", *ACTIONS, "protected_paths"}
            or type(policy["schema_version"]) is not int or policy["schema_version"] != 1
            or policy["mode"] not in C.MODES):
        raise ValueError
    for action in ACTIONS:
        group = policy[action]
        if (not isinstance(group, dict) or set(group) != {"command_prefixes", "tools"}
                or not isinstance(group["command_prefixes"], list) or not isinstance(group["tools"], list)
                or any(not isinstance(a, list) or not valid_prefix(a) for a in group["command_prefixes"])
                or not all(valid_tool(t) for t in group["tools"])):
            raise ValueError
    paths = policy["protected_paths"]
    if not isinstance(paths, list) or any(not isinstance(p, str) or not Path(p).is_absolute()
                                          or C.has_control(p) or os.path.normpath(p) != p for p in paths):
        raise ValueError
    return policy


def load(path):
    full = Path(C.clean_path(path))
    if C.check_chain(full.parent) is not None:
        raise ValueError
    return parse_policy(C.inspect(full)[0])


def protected(request, data, paths):
    if not paths:
        return False
    candidates = [data[key] for key in ("path", "file_path") if key in data]
    if not candidates and request["tool_name"] == "patch" and isinstance(data.get("patch"), str):
        candidates = [path.strip() for path in PATCH_HEADER.findall(data["patch"])]
    if not candidates:
        raise ValueError
    for value in candidates:
        if not isinstance(value, str) or not value.strip() or C.has_control(value):
            raise ValueError
        if value.startswith("~/") or (os.name == "nt" and value.startswith("~\\")):
            home = C.home_directory()
            if not Path(home).is_absolute():
                raise ValueError
            value = os.path.join(home, value[2:])
        if os.name == "nt":
            C.windows_path(value)
        if not Path(value).is_absolute():
            cwd = request.get("cwd", os.getcwd())
            if not isinstance(cwd, str) or not Path(cwd).is_absolute():
                raise ValueError
            if os.name == "nt":
                C.windows_path(cwd)
            value = os.path.join(cwd, value)
        # Lexical only. Never open a requested file or resolve arbitrary links.
        normalized = os.path.normpath(value)
        if os.name == "posix":
            normalized = "/" + normalized.lstrip("/")
        if any(normalized.casefold() == p.casefold() for p in paths):
            return True
    return False


def command_segments(command):
    if not isinstance(command, str) or not command.strip() or C.has_control(command, "\t\n"):
        raise ValueError
    # Preserve drive paths as single literal tokens, never collapse them to
    # executable basenames for permission matching.
    if os.name == "nt":
        command = re.sub(r"""(?<!\S)[A-Za-z]:\\[^\s'";&|()]+""",
                         lambda m: m[0].replace("\\", "/"), command)
    # shlex normally consumes newlines as whitespace. Preserve command boundaries.
    command = SHELL_LITERAL.sub(lambda m: m[0].translate(MASK), command).replace("\n", " ; ")
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments, words = [], []
    try:
        for word in lexer:
            if re.fullmatch(r"[;&|()]+", word):
                if words:
                    segments.append(words)
                    words = []
            else:
                words.append(word.translate(UNMASK))
    except ValueError:
        return []  # Unfinished quoting or escape. Defer to Hermes.
    if words:
        segments.append(words)
    return segments


def approval(field, rule):
    # Stable for a rule, independent of runtime arguments and session metadata.
    key = hashlib.sha256(json.dumps([field, rule]).encode()).hexdigest()[:24]
    return {"action": "approve", "message": "Agent Permission Kit requests human approval.",
            "rule_key": "apk-" + key}


def match_rules(policy, field, matches):
    for action in ACTIONS:
        for rule in policy[action][field]:
            if not matches(rule):
                continue
            if action == "deny":
                return {"action": "block", "message": BLOCKED}
            if action == "allow" or policy["mode"] == "full":
                return {}
            return approval(field, rule)
    return {}


def decide(policy, request):
    if not isinstance(request, dict) or request.get("hook_event_name") != "pre_tool_call":
        raise ValueError
    tool, data = request.get("tool_name"), request.get("tool_input")
    if (not isinstance(tool, str) or not tool or tool.strip() != tool or C.has_control(tool)
            or not isinstance(data, dict)):
        raise ValueError
    if tool in ("write_file", "patch"):
        return {"action": "block", "message": BLOCKED} if protected(
            request, data, policy["protected_paths"]) else {}
    if tool == "terminal":
        pending = {}
        keys = set()
        for words in command_segments(data.get("command")):
            result = match_rules(policy, "command_prefixes", lambda rule: words[:len(rule)] == rule)
            if result.get("action") == "block":
                return result
            # An allow applies only to its own segment. Later denies still take precedence.
            if result:
                pending = result
                keys.add(result["rule_key"])
        # A remembered choice for one rule must not cover a different set of asks.
        return approval("compound", sorted(keys)) if len(keys) > 1 else pending
    if tool.startswith("mcp_"):
        def matches(rule):
            return tool.startswith(rule[:-1]) if rule.endswith("_*") else tool == rule

        return match_rules(policy, "tools", matches)
    return {}


def main(argv):
    C.cli_output()
    try:
        if len(argv) != 2 or argv[0] != "--policy":
            raise ValueError
        policy = load(argv[1])
    except (C.Failure, OSError, ValueError, RecursionError, OverflowError):
        return {"action": "block", "message": LOAD_ERROR}
    try:
        return decide(policy, decode(sys.stdin.buffer.read(C.MAX_RULES + 1)))
    except (C.Failure, ValueError, OSError, KeyError, RecursionError, OverflowError):
        return {"action": "block", "message": INVALID}


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
