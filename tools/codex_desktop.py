"""Opt-in, session-scoped Codex desktop observations. Never installs or trusts a hook."""

import argparse
from collections import Counter
import getpass
from http.server import HTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import time
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as common
import apk_observe as obs
import permission_report as report

PAIR_FILE = "desktop-sessions.jsonl"
THREAD_HASH_FIELD = "session"
MAX_DAYS = report.MAX_DAYS
DAY = report.DAY
HEX = re.compile("[0-9a-f]{24}")
THREAD = re.compile(r"(?:codex://threads/)?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?", re.I)


def now():
    return time.time_ns() // 1_000_000


def session_key(value):
    match = THREAD.fullmatch(value) if isinstance(value, str) else None
    if not match:
        return None
    return obs.digest("desktop-thread", match[1].lower())


def private_directory(path, create=False):
    if not path.is_absolute():
        raise ValueError
    if obs.check_directory(path) is not None:
        if not create:
            return False
        path.mkdir(mode=0o700, parents=True)
        obs.check_directory(path)
    info = path.lstat()
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError
    return True


def private_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if common.is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError
    return True


def _selections(directory):
    """Last explicit pair/stop wins. Never use a partial or unrecognized record."""
    path = directory / PAIR_FILE
    active = {}
    if not private_directory(directory) or not private_file(path):
        return active
    raw, _ = common.inspect(path)
    for line in raw.splitlines():
        row = json.loads(line)
        if (not isinstance(row, dict) or set(row) != {THREAD_HASH_FIELD, "project", "start", "until"}
                or not all(isinstance(row[k], str) and HEX.fullmatch(row[k]) for k in (THREAD_HASH_FIELD, "project"))
                or not all(type(row[k]) is int for k in ("start", "until"))
                or not 0 <= row["until"] - row["start"] <= MAX_DAYS * DAY):
            raise ValueError
        active[row[THREAD_HASH_FIELD]] = row
    return active


def bindings(directory):
    at = now()
    return {k: row for k, row in _selections(directory).items() if row["start"] <= at < row["until"]}


def enroll(directory, thread, project=None, days=MAX_DAYS):
    """A local owner declaration, never evidence about which UI approved an operation."""
    key = session_key(thread)
    if not key or not 1 <= days <= MAX_DAYS:
        raise ValueError
    active = bindings(directory)
    if project is None:
        if key not in active:
            raise ValueError
        alias, days = active[key]["project"], 0
    else:
        if not re.fullmatch("[a-zA-Z0-9_-]{1,48}", project):
            raise ValueError
        alias = obs.digest(project)
        if key in active and active[key]["project"] != alias:
            raise ValueError
    private_directory(directory, create=True)
    start = now()
    row = {THREAD_HASH_FIELD: key, "project": alias, "start": start, "until": start + days * DAY}
    data = (json.dumps(row, separators=(",", ":")) + "\n").encode()
    path = directory / PAIR_FILE
    flags = os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not private_file(path) or not os.path.samestat(info, path.lstat()) or info.st_size + len(data) > common.MAX_RULES:
            raise ValueError
        if os.write(fd, data) != len(data):
            raise OSError
    finally:
        os.close(fd)
    if (key in bindings(directory)) != bool(days):
        raise ValueError


def observe(directory, data, at=None, clock="received", cats=None):
    hook = "hook_event_name" in data
    field = obs.HOOK_THREAD_FIELD if hook else "conversation.id"
    thread_id = data.get(field)
    if not isinstance(thread_id, str) or len(thread_id) != 36:
        return False
    key = session_key(thread_id)
    if not key:
        return False
    bound = bindings(directory).get(key)
    if not bound or (at is not None and not bound["start"] <= at < bound["until"]):
        return False
    journal = obs.Journal(directory, "", cats, project_hash=bound["project"])
    obs.codex(journal, {**data, field: thread_id.lower()}, at, platform=obs.DESKTOP, clock=clock)
    return True


def workspace_hook(workspace, directory, data, start, until, *, exclude=(), cats=None):
    """Explicit, time-limited workspace pilot. Never used by the default paired-only hook."""
    at = now()
    if not (start <= at < until <= start + MAX_DAYS * DAY):
        return False
    if (not isinstance(data, dict) or data.get("hook_event_name") not in obs.HOOK_EVENTS
            or "event.name" in data or data.get("tool_name") != "Bash"):
        return False
    raw = data.get("cwd")
    if not isinstance(raw, str) or not workspace.is_absolute() or workspace == Path(workspace.anchor):
        return False
    cwd = Path(raw)
    if not cwd.is_relative_to(workspace) or any(cwd.is_relative_to(p) for p in exclude):
        return False
    # Reject missing paths, traversal and all links, including links pointing *into* the workspace.
    if obs.check_directory(cwd) is not None:
        return False
    thread_id = data.get(obs.HOOK_THREAD_FIELD)
    key = session_key(thread_id)
    if not key or len(thread_id) != 36:
        return False
    args = data.get("tool_input")
    if isinstance(args, dict) and any(
            isinstance(args.get(k), str) and re.search(r"\bAPK_(?:CONTROL|ASK)\b", args[k])
            for k in ("cmd", "command")):
        return False
    selected = directory / "desktop"
    if (not private_directory(directory) or not private_directory(selected)
            or not private_file(selected / PAIR_FILE)):
        return False
    choices = _selections(selected)
    if not choices:
        return False
    if key in choices:
        # A stopped or expired session must not fall through to the unidentified client bucket.
        return observe(selected, data, at=at, cats=cats)
    other = directory / "unattributed"
    if not private_directory(other):
        return False
    parts = cwd.relative_to(workspace).parts
    project = parts[1] if len(parts) > 1 and parts[0] == "Projects" else "workspace"
    journal = obs.Journal(other, project, cats)
    obs.codex(journal, {**data, obs.HOOK_THREAD_FIELD: thread_id.lower()}, at)
    return True


def preview(directory, port, policy=None):
    if os.name != "posix":
        raise ValueError
    args = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "hook", "--directory", str(directory)]
    if policy:
        args.extend(("--policy", str(policy)))
    command = shlex.join(args)
    handler = [{"matcher": ".*", "hooks": [{"type": "command", "command": command, "timeout": 5}]}]
    print("Preview only · review and merge separately. No file or trust change.")
    print(json.dumps({"hooks": {name: handler for name in obs.HOOK_EVENTS}}, indent=2))
    print("\nOptional OTLP · all local clients sharing the exporter can send raw data into memory.")
    print("Start the matching listener first. Never replace another exporter without reviewing it.")
    print('[otel]\nlog_user_prompt = false\ntool_result.max_bytes = 0')
    print('exporter = { otlp-http = { endpoint = "http://127.0.0.1:' + str(port) + '/v1/logs", protocol = "json" } }')


def listen(directory, port, cats):
    def consume(payload):
        for data, at, clock in obs.otlp_records(payload):
            observe(directory, data, at, clock, cats)

    with HTTPServer(("127.0.0.1", port), obs.Receiver) as server:
        server.consume = consume
        print("Desktop OTLP · 127.0.0.1", server.server_port, "· only paired sessions are saved", flush=True)
        server.serve_forever()


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def execution_index(directory, stream):
    """Optional commandExecution projection, read only from an explicit pipe. Never append to the journal."""
    selections = _selections(directory)
    codes = {}
    limit = 4096
    while line := stream.readline(limit + 1):
        if len(line) > limit:
            raise ValueError
        item = json.loads(line, object_pairs_hook=_unique_fields)
        if not isinstance(item, dict) or set(item) != {"threadId", "id", "status", "exitCode"}:
            raise ValueError
        thread, call = item["threadId"], item["id"]
        key = session_key(thread)
        if not key or len(thread) != 36 or not isinstance(call, str) or not call.strip():
            raise ValueError
        code, state = item["exitCode"], item["status"]
        if code is not None and type(code) is not int:
            raise ValueError
        if state != ("completed" if code == 0 else "failed"):
            raise ValueError
        if key not in selections:
            continue
        project = selections[key]["project"]
        operation = obs.digest(obs.DESKTOP, project, thread.lower(), call)
        identity = (obs.DESKTOP, project, operation)
        previous = codes.setdefault(identity, code)
        if previous != code:
            codes[identity] = "conflict"
    return {key: ("exit_conflict" if code == "conflict" else "failed_no_exit" if code is None
                  else "exit_zero" if code == 0 else "exit_nonzero") for key, code in codes.items()}


def weekly(directory, project=None, policy=None, *, days=7, executions=None):
    end = now() + 1
    path = directory / obs.FILE
    active = bindings(directory)
    print("桌面会话 · 当前已选择", len(active), "· 仅统计本人指定的会话，不推断实际客户端。")
    if not active:
        print("当前未选择有效会话。新事件不会记入此目录。")
    if not private_directory(directory) or not private_file(path):
        print("没有桌面日志。无法据此判断审批次数。")
        return
    rows = []
    invalid = 0
    sources = Counter()
    recent = []
    for row in report.read(path):
        if not obs.valid(row):
            invalid += 1
        elif row["platform"] == obs.DESKTOP:
            rows.append(row)
            if end - days * DAY <= row["at"] < end:
                recent.append(row["at"])
                sources["hook" if row["source"] == "hook" else "otel"] += 1
    if invalid:
        print("全文件无效记录", invalid)
    if not recent:
        print(f"近 {days} 天无桌面样本。请检查会话、Hook 信任和投递，不能据此认定零审批。")
        return
    totals, groups = report.summarize(rows, end, days=days, executions=executions)
    print(f"近 {days} 天收到 Hook 事件", sources["hook"], "· 遥测事件", sources["otel"],
          "· 最近一次距今", (end - 1 - max(recent)) // 60000, "分钟")
    print("有编号的审批请求涉及", totals["requests"], "次操作，另有无编号请求回调",
          totals["unlinked_requests"], "条。不能相加当作弹窗数。")
    print("有编号请求中 · 有人工选择", totals["request_user"], "· 自动裁决", totals["request_automatic"],
          "· 缺少明确裁决", totals["request_unresolved"])
    print("打扰来源分布（按操作去重）·", report.origin_summary(totals), "· 来源缺失或冲突归为 unknown")
    if totals["spans"]:
        print("工具开始到结束最长", f"{totals['max_span_ms']/1000:.1f}", "秒 · 至少 5 分钟",
              report.rate(totals["spans_ge_5m"], totals["spans"]), "。包含执行时间，不能当作审批等待。")
    if executions is not None:
        print("另行核对执行记录 · 退出码为零", totals["exit_zero"], "· 非零", totals["exit_nonzero"],
              "· 失败但无退出码", totals["failed_no_exit"], "· 冲突", totals["exit_conflict"],
              "· 缺失", totals["exit_missing"])
    per_project = {}
    for (_, project_hash, _), counts in groups.items():
        per_project.setdefault(project_hash, Counter()).update(counts)
    for project_hash, c in sorted(per_project.items()):
        print("项目", project_hash[:8], "· 双端关联", c["joined"], "· 仅 Hook", c["hook_only"],
              "· 仅遥测", c["telemetry_only"])
    if sources["hook"] and sources["otel"] and not totals["joined"]:
        print("两种来源没有同一操作的关联证据。")
    print("明确人工批准", totals["approved"], "· 明确人工拒绝", totals["denied"],
          "· 配置裁决", totals["config_decisions"], "· 自动审核裁决", totals["reviewer_decisions"])
    if not sources["otel"]:
        print("只收到 Hook，单靠回调无法核实用户决定和执行结果。")
    if not sources["hook"]:
        print("未收到 Hook，无法核实审批请求或等待。")
    if not totals["timed"]:
        print("没有可计时样本。无法判断等待时间。")
    print(report.render(rows, end, project=project, policy=policy, days=days, executions=executions))


def main(argv=None):
    common.cli_output()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "pair", "stop", "hook", "listen", "report"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("--directory", type=Path, required=True, help="absolute path to private desktop journal")
        if name in ("preview", "hook", "listen", "report"):
            sub.add_argument("--policy", type=Path)
        if name in ("preview", "listen"):
            sub.add_argument("--port", type=int, default=4318)
        if name in ("pair", "report"):
            sub.add_argument("--project", required=name == "pair", help="local alias")
        if name == "pair":
            sub.add_argument("--days", type=int, default=MAX_DAYS)
        if name == "report":
            sub.add_argument("--days", type=int, choices=range(1, MAX_DAYS+1), default=7)
            sub.add_argument("--executions-stdin", action="store_true",
                             help="cross-check projected command execution metadata on stdin, in memory only")
    args = parser.parse_args(argv)
    if os.name != "posix" and args.command == "hook":
        return 0
    directory = args.directory
    try:
        if not directory.is_absolute() or not 1 <= getattr(args, "port", 4318) <= 65535:
            raise ValueError
        policy = getattr(args, "policy", None)
        if policy and not policy.is_absolute():
            raise ValueError
        if args.command == "preview":
            private_directory(directory)
            preview(directory, args.port, policy)
        elif args.command in ("pair", "stop"):
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                raise ValueError
            print("仅限本人指定的桌面会话。请勿在 Hermes 或 CLI 中复用同一会话。")
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                thread = getpass.getpass("桌面会话 ID 或 codex://threads/ 链接（不回显）> ").strip()
            enroll(directory, thread, getattr(args, "project", None), getattr(args, "days", MAX_DAYS))
            print("已停止接收该会话的新事件。" if args.command == "stop" else
                  f"已选择该会话 {args.days} 天。尚未验证事件投递。")
        elif args.command == "report":
            if args.executions_stdin and sys.stdin.isatty():
                raise ValueError
            results = execution_index(directory, sys.stdin.buffer) if args.executions_stdin else None
            weekly(directory, args.project, policy, days=args.days, executions=results)
        else:
            cats = obs.policy_categories(str(policy)) if policy else None
            if args.command == "hook":
                data = obs.read_hook(sys.stdin.buffer)
                if data:
                    observe(directory, data, cats=cats)
            else:
                bindings(directory)
                listen(directory, args.port, cats)
    except KeyboardInterrupt:
        return 0
    except (getpass.GetPassWarning, EOFError):
        print("无法安全读取会话标识。未更改选择。", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, common.Failure):
        print("桌面观察不可用。请检查会话、私有目录、输入及端口。", file=sys.stderr)
        return 0 if args.command == "hook" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
