"""Opt-in local permission observations. Never answer an approval or store a payload."""

import argparse
import hashlib
import json
import os
import re
import shlex
import stat
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import _common as common
from permission_presets import PRESETS


DECISIONS = ("approved", "denied", "auto", "blocked", "timeout", "cancelled", "unknown", "shared")
ORIGINS = ("rule", "sandbox", "escalation", "unknown")
RESULTS = ("ok", "error")
TASKS = ("completed", "failed", "abandoned")
SOURCES = {"codex": ("hook", "user", "config", "reviewer", "otel", "manual"),
           "hermes": ("cli", "gateway", "smart", "other", "tool", "manual")}
ROUTINES = {"routine_git_read": PRESETS["readonly_git"], "routine_build_test": PRESETS["common_build"]}
SHAPES = ("document_write", "redirect_write", "python_run", "git_stage", "shell_script")
CATEGORIES = (*common.BUILTIN, *ROUTINES, *SHAPES, "other", "unclassified")
DEFAULTS = {key: {} for key in common.BUILTIN}
FILE = "permissions.jsonl"
DESKTOP = "codex_desktop"
HOOK_EVENTS = {"PreToolUse": "start", "PermissionRequest": "request", "PostToolUse": "finish"}
HOOK_THREAD_FIELD = "session_id"
HERMES_USER_CHOICES = dict.fromkeys(("once", "session", "always"), "approved") | {"deny": "denied"}
OTEL_EVENTS = ("codex.tool_decision", "codex.tool_result")
BASE_FIELDS = {"v", "at", "platform", "project", "op", "source", "event", "category"}
DESKTOP_EVENTS = {
    "hook": ("start", "request", "request_gap", "finish", "gap"),
    "user": ("approved", "denied", "timeout", "cancelled", "unknown", "gap"),
    "config": ("auto", "blocked", "timeout", "cancelled", "unknown", "gap"),
    "reviewer": ("auto", "blocked", "timeout", "cancelled", "unknown", "gap"),
    "otel": ("ok", "error", "unknown", "timeout", "cancelled", "gap"),
}


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:24]


def category_id(name):
    return name if name in common.BUILTIN else "custom-" + digest(name)[:12]


def policy_categories(path, *, parsed=None):
    # Callers checking other policy fields can share the same validated snapshot.
    if parsed is None:
        parsed = common.parse(common.read_config(path), os.path.dirname(path))
    return parsed.cats


def valid(row):
    """Only the small versioned vocabulary may enter the journal or report."""
    if (not isinstance(row, dict) or type(row.get("v")) is not int
            or type(row.get("at")) is not int or not 0 <= row["at"] < 10**15
            or ("origin" in row and (not isinstance(row["origin"], str) or row["origin"] not in ORIGINS))
            or not all(isinstance(row.get(k), str) for k in BASE_FIELDS - {"v", "at"})):
        return False
    fields = set(row) - {"origin"}
    if row["platform"] == DESKTOP:
        if (row["v"] != 2 or fields != BASE_FIELDS | {"clock"}
                or row["clock"] not in ("event", "observed", "received")
                or row["event"] not in DESKTOP_EVENTS.get(row["source"], ())):
            return False
    elif (row["v"] != 1 or fields != BASE_FIELDS or row["source"] not in SOURCES.get(row["platform"], ())
          or row["event"] not in (*DECISIONS, *RESULTS, *TASKS, "request", "start", "finish", "gap", "request_gap")):
        return False
    return (bool(re.fullmatch("[0-9a-f]{24}", row["project"]))
            and bool(re.fullmatch("[0-9a-f]{24}", row["op"]))
            and (row["category"] in CATEGORIES or bool(re.fullmatch("custom-[0-9a-f]{12}", row["category"]))))


def _words(command):
    try:
        # POSIX shlex consumes unquoted backslashes before basename extraction.
        drive = re.match(r"^[a-zA-Z]:[\\/][^\s'\";|&]+(?=\s|$)", command)
        if drive:
            return (drive[0], *shlex.split(command[drive.end():]))
        return tuple(shlex.split(command))
    except ValueError:
        return ()


def _policy_label(cats, tool, argv):
    for name, rules in cats.items():
        prefixes = (*common.BUILTIN_PREFIXES.get(name, ()), *rules.get("command_prefixes", ()))
        if tool in rules.get("tools", ()) or any(argv[:len(p)] == p for p in prefixes):
            return category_id(name)
    return None


def _cat_write(header, body):
    """Recognize one output redirection without interpreting here-document contents."""
    if any(ch in header for ch in "#;&|()$\x60*?[]\\"):
        return None
    # POSIX shlex removes quotes. A literal '>' argument must not become an operator.
    quoted = re.findall(r"""(?:'[^']*'|"[^"]*")""", header)
    if any("<" in arg or ">" in arg for arg in quoted):
        return None
    lexer = shlex.shlex(header, posix=True, punctuation_chars="<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return None
    if "<<" in words:
        if (len(words) < 3 or words[-2] != "<<" or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", words[-1])
                or not body or body[-1] != words[-1] or words[-1] in body[:-1]):
            return None
        words = words[:-2]
    elif body:
        return None
    if (len(words) < 3 or words[-2] not in (">", ">>")
            or any(">" in w or "<" in w for w in words[:-2])
            or not words[-1] or any(c in words[-1] for c in "<>")):
        return None
    return "document_write" if words[-1].lower().endswith((".md", ".mdx", ".rst", ".txt")) else "redirect_write"


def classify(cats, tool, command):
    # Labels describe form, never safety. Do not expand the shell, open a target or retain argv.
    text = command.strip() if isinstance(command, str) else ""
    wrapped = bool(re.match(r"^(?:/[^ \t]*/)?(?:ba|z)?sh[ \t]", text))
    if wrapped:
        outer = _words(text)
        label = _policy_label(cats, tool, outer)
        if label:
            return label
        if len(outer) != 3 or outer[1] not in ("-c", "-lc"):
            return "shell_script"
        text = outer[2].strip()
    lines = text.splitlines()
    # A common directory guard followed by the actual command.
    if len(lines) > 1 and re.fullmatch(r"cd [\w./-]+ \|\| exit [1-9]", lines[0]):
        label = _policy_label(cats, tool, _words(lines[0]))
        if label:
            return label
        lines = lines[1:]
    header = lines[0] if lines else ""
    argv = _words(header)
    label = _policy_label(cats, tool, argv)
    if label:
        return label
    executable = re.split(r"[\\/]", argv[0])[-1] if argv else ""
    if argv and ("\\" in argv[0] or executable.lower().endswith(".exe")):
        executable = executable.lower().removesuffix(".exe")
        argv = (executable, *argv[1:])
        label = _policy_label(cats, tool, argv)
        if label:
            return label
    if executable == "cat" and ">" in header:
        return _cat_write(header, lines[1:]) or "shell_script"
    simple = len(lines) == 1 and not any(c in header for c in ";&|<>()$\x60")
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", executable):
        args = argv[1:]
        while args and args[0] in ("-I", "-B", "-S", "-u"):
            args = args[1:]
        if simple and args[:2] in (("-m", "unittest"), ("-m", "pytest")):
            return "routine_build_test"
        return "python_run"
    if simple and argv[:2] == ("git", "add"):
        return "git_stage"
    if simple:
        for bucket, prefixes in ROUTINES.items():
            if any(argv[:len(p)] == p for p in prefixes):
                return bucket
    if wrapped or len(lines) > 1:
        return "shell_script"
    return "other" if argv or tool and tool not in ("exec_command", "shell", "Bash", "terminal") else "unclassified"


def check_directory(directory):
    try:
        return common.check_chain(common.clean_path(str(directory)))
    except common.Failure:
        raise ValueError("unsafe log directory") from None


class Journal:
    def __init__(self, directory, project, cats=None, *, project_hash=None):
        self.path = Path(directory) / FILE
        self.project = digest(project) if project_hash is None else project_hash
        self.cats = DEFAULTS if cats is None else cats

    @classmethod
    def enabled(cls):
        directory = os.environ.get("APK_LOG_DIR")
        if not directory:
            return None
        if not Path(directory).is_absolute() or not os.environ.get("APK_PROJECT"):
            raise ValueError("use an absolute APK_LOG_DIR and an APK_PROJECT alias")
        config = os.environ.get("APK_POLICY")
        cats = policy_categories(config) if config else None
        return cls(directory, os.environ["APK_PROJECT"], cats)

    def record(self, platform, source, event, session, call, tool="", command="", at=None, *,
               clock="received", origin="unknown"):
        if at is None:
            at = time.time_ns() // 1_000_000
        if not all(isinstance(part, str) and part.strip() for part in (session, call)):
            event = "request_gap" if event == "request" else "gap"
        row = dict(v=1, at=at, platform=platform, project=self.project,
                   op=digest(platform, self.project, session, call), source=source,
                   event=event, category=classify(self.cats, tool, command), origin=origin)
        if platform == DESKTOP:
            row.update(v=2, clock=clock)
        if not valid(row):
            raise ValueError("invalid observation")
        check_directory(self.path.parent)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        check_directory(self.path.parent)
        data = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_BINARY", 0)
        if os.path.lexists(self.path) and common.is_link(self.path.lstat()):
            raise OSError("linked journal")
        fd = os.open(self.path, flags, 0o600)
        try:
            info = os.fstat(fd)
            current = self.path.lstat()
            if common.is_link(current) or not os.path.samestat(info, current):
                raise OSError("journal changed")
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (os.name == "posix" and info.st_mode & 0o077):
                raise ValueError("expected a private regular journal")
            if os.write(fd, data) != len(data):
                raise OSError("short append")
        finally:
            os.close(fd)


def unique_origin(labels):
    known = set(labels) - {"unknown"}
    return next(iter(known)) if len(known) == 1 else "unknown"


def approval_origin(data, *, hermes=False, permissions=None):
    """Use explicit provenance only. Neither a decision nor its actor explains why it happened."""
    evidence = set()
    fields = ("approval_source", "decision_source", "permission_source")
    rule_labels = ("rule", "permission_rule", "prefix_rule", "deny_rule", "pre_tool_call")
    boundaries = ("sandbox_denied", "sandbox_violation", "sandbox_restricted")
    if hermes:
        fields += ("surface",)
        for key in ("pattern_key", "rule_key"):
            value = data.get(key)
            if value in rule_labels or (isinstance(value, str) and value.startswith("apk-") and len(value) > 4):
                evidence.add("rule")
    else:
        fields += ("source",)
        for value in (permissions, data.get("sandbox_permissions")):
            if value == "require_escalated":
                evidence.add("escalation")
            elif value in boundaries:
                evidence.add("sandbox")
    for field in fields:
        label = data.get(field)
        if label in rule_labels:
            evidence.add("rule")
        elif label == "sandbox" or label in boundaries:
            evidence.add("sandbox")
        elif label in ("escalation", "require_escalated"):
            evidence.add("escalation")
    if any(data.get(k) is True for k in boundaries):
        evidence.add("sandbox")
    if data.get("escalation") is True or data.get("requires_escalation") is True:
        evidence.add("escalation")
    return unique_origin(evidence)


def hermes(log, hook, data):
    if log is None:
        return
    source = data.get("surface")
    if source not in ("cli", "gateway", "smart"):
        source = "other"
    choice = data.get("choice")
    if hook in ("on_tool_start", "post_tool_call"):
        source = "tool"
        event = "start" if hook == "on_tool_start" else {
            "ok": "ok", "error": "error", "blocked": "blocked"}.get(data.get("status"), "unknown")
    elif hook not in ("pre_approval_request", "post_approval_response"):
        return
    elif hook == "pre_approval_request":
        # Both may fall through to a fresh prompt. Only a response proves reuse.
        if source == "smart" or data.get("coalesced"):
            return
        event = "request"
    elif choice in ("timeout", "cancelled"):
        event = choice
    elif data.get("coalesced"):
        event = "shared"
    elif source == "smart" or data.get("decided_by") == "aux_llm":
        source = "smart"
        event = {"smart_approve": "auto", "smart_deny": "blocked"}.get(choice, "unknown")
    elif source in ("cli", "gateway") and data.get("decided_by") in (None, "user"):
        event = HERMES_USER_CHOICES.get(choice, "unknown")
    else:
        event = "unknown"
    args = data.get("args")
    command = data.get("command") or (args.get("command") if isinstance(args, dict) else "")
    log.record("hermes", source, event, data.get("session_id"), data.get("tool_call_id"),
               data.get("tool_name"), command, origin=approval_origin(data, hermes=True))


def codex(log, data, at=None, *, platform="codex", clock="received"):
    if log is None:
        return
    hook = "hook_event_name" in data
    if hook and "event.name" in data:
        return
    name = data.get("hook_event_name") if hook else data.get("event.name")
    tool = data.get("tool_name", "")
    thread_id = data.get(HOOK_THREAD_FIELD if hook else "conversation.id")
    call = data.get("tool_use_id" if hook else "call_id")
    args = data.get("tool_input", {}) if hook else {}
    if hook:
        if name not in HOOK_EVENTS:
            return
        source = "hook"
        event = HOOK_EVENTS[name]
    elif name == "codex.tool_decision":
        source = {"user": "user", "config": "config", "automatedreviewer": "reviewer",
                  "automated_reviewer": "reviewer"}.get(str(data.get("source")).lower(), "otel")
        decision = data.get("decision")
        event = {"timed_out": "timeout", "abort": "cancelled"}.get(decision, "unknown")
        if source != "otel":
            if decision in ("approved", "approved_for_session", "approved_with_amendment",
                            "approved_mcp_policy_amendment", "approved_with_network_policy_allow"):
                event = "approved" if source == "user" else "auto"
            elif decision in ("denied", "denied_with_network_policy_deny"):
                event = "denied" if source == "user" else "blocked"
    elif name == "codex.tool_result":
        source = "otel"
        event = {"true": "ok", "false": "error"}.get(str(data.get("success")).lower(), "unknown")
        args = data.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
    else:
        return
    command = (args.get("cmd") or args.get("command")) if isinstance(args, dict) else ""
    if tool == "apply_patch":
        command = ""  # a patch is never a shell command
    # A third-party tool can define unrelated arguments with the same names.
    permissions = None
    if tool in ("", "Bash", "exec_command", "shell", "shell_command") and isinstance(args, dict):
        permissions = args.get("sandbox_permissions")
    log.record(platform, source, event, thread_id, call, tool, command, at, clock=clock,
               origin=approval_origin(data, permissions=permissions))


def read_hook(stream):
    raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("hook too large")
    data = json.loads(raw)
    if (isinstance(data, dict) and "event.name" not in data
            and data.get("hook_event_name") in HOOK_EVENTS):
        return data
    return None


def otlp_records(payload):
    """Consume HTTP/JSON log records. Ignore non-tool records and resource metadata."""
    for resource in payload["resourceLogs"]:
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                attrs = {}
                for pair in record.get("attributes", []):
                    value = pair["value"]
                    attrs[pair["key"]] = value.get("stringValue", value.get("boolValue"))
                if record.get("eventName"):
                    attrs.setdefault("event.name", record["eventName"])
                if "hook_event_name" in attrs or attrs.get("event.name") not in OTEL_EVENTS:
                    continue
                # OTLP JSON can encode an unset timestamp as the nonempty string "0".
                # Prefer event time, then observation time, then Journal.record's local clock.
                for key, clock in (("timeUnixNano", "event"), ("observedTimeUnixNano", "observed")):
                    value = str(record.get(key, ""))
                    if re.fullmatch("[0-9]{1,21}", value) and int(value) >= 1_000_000:
                        yield attrs, int(value) // 1_000_000, clock
                        break
                else:
                    yield attrs, None, "received"


def otlp(log, payload):
    for attrs, at, clock in otlp_records(payload):
        codex(log, attrs, at, clock=clock)


class Receiver(BaseHTTPRequestHandler):
    timeout = 5
    def log_message(self, *args):
        pass  # request paths and headers are never logged

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", 0))
            if (self.path != "/v1/logs" or self.headers.get_content_type() != "application/json"
                    or not 0 < size <= 8 * 1024 * 1024):
                self.send_error(400)
                return
            payload = json.loads(self.rfile.read(size))
            if hasattr(self.server, "consume"):
                self.server.consume(payload)
            else:
                otlp(self.server.journal, payload)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
            self.send_error(400)
            return
        except OSError:
            self.send_error(500)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")


def main():
    common.cli_output()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("hook", help="observe one Codex hook from stdin without returning a decision")
    listen = sub.add_parser("listen", help="receive Codex OTLP/HTTP JSON locally until interrupted")
    listen.add_argument("--port", type=int, default=4318)
    task = sub.add_parser("task", help="explicit task outcome, independent of tool results")
    task.add_argument("platform", choices=SOURCES)
    task.add_argument("outcome", choices=TASKS)
    task.add_argument("alias", help="one non-sensitive alias per task")
    args = parser.parse_args()
    try:
        log = Journal.enabled()
        if log is None:
            if args.command == "hook":
                return 0
            parser.error("set APK_LOG_DIR and APK_PROJECT to opt in")
        if args.command == "hook":
            data = read_hook(sys.stdin.buffer)
            if data is not None:
                codex(log, data)
        elif args.command == "task":
            log.record(args.platform, "manual", args.outcome, "task", args.alias)
        else:
            with HTTPServer(("127.0.0.1", args.port), Receiver) as server:
                server.journal = log
                print(f"Listening on 127.0.0.1:{server.server_port} for project {log.project[:8]}", flush=True)
                server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError, common.Failure):
        print("Permission observer unavailable. Check input and local settings.", file=sys.stderr)
        return 0 if args.command == "hook" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
