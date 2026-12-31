"""Only invented threads, disposable files, local socket pairs and synthetic callbacks."""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import warnings
from unittest.mock import patch
import uuid

if __package__:
    from .cli_runner import isolated_env, symlink
else:
    from cli_runner import isolated_env, symlink

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import apk_observe as obs
import codex_desktop as desktop
import permission_report as report

START = 1900000000000


def hook_for(thread, **fields):
    fields["session_id"] = thread
    return fields


class DesktopTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.directory = self.root / "desktop sample"
        self.path = self.directory / obs.FILE
        self.app, self.cli = str(uuid.uuid4()), str(uuid.uuid4())
        clock = patch.object(obs.time, "time_ns", return_value=START * 1000000)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.env = isolated_env({"HOME": str(self.root), "CODEX_HOME": str(self.root / "unused")})
        self.hook = hook_for(self.app, hook_event_name="PermissionRequest", tool_use_id="secret-call",
                             tool_name="Bash", tool_input={"command": "git push secret-argument"},
                             cwd="secret-location", transcript_path="secret-transcript", tool_response="secret-result")
        self.decision = {"event.name": "codex.tool_decision", "conversation.id": self.app, "call_id": "secret-call",
                         "tool_name": "exec_command", "decision": "approved", "source": "User"}
        self.result = {**self.decision, "event.name": "codex.tool_result", "success": True,
                       "arguments": json.dumps({"cmd": "git push secret-data"}), "output": "secret-result"}

    def pair(self):
        desktop.enroll(self.directory, "codex://threads/" + self.app, "secret-project")

    def run_cli(self, name, *args, payload=""):
        return subprocess.run([sys.executable, "-I", "-B", desktop.__file__, name, "--directory",
                               str(self.directory), *args], input=payload, env=self.env, cwd=self.root,
                              text=True, capture_output=True, timeout=10, encoding="utf-8")

    def weekly(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            desktop.weekly(self.directory)
        return stream.getvalue()

    def totals(self):
        return report.summarize(report.read(self.path), desktop.now()+1)

    def test_no_enrollment_no_collection_no_false_zero(self):
        self.assertFalse(desktop.observe(self.directory, self.hook))
        self.assertFalse(desktop.observe(self.directory, self.decision))
        self.assertIn("无法", self.weekly())
        self.assertFalse(self.directory.exists())
        self.assertNotEqual(0, self.run_cli("pair", "--project", "example", payload=self.app).returncode)
        self.assertFalse(self.directory.exists())

    def test_enrollment_expiry_revocation_and_conflict(self):
        self.pair()
        with self.assertRaises(ValueError):
            desktop.enroll(self.directory, self.app, "another")
        self.assertFalse(desktop.observe(self.directory, self.decision, START-1))
        self.assertTrue(desktop.observe(self.directory, self.hook))
        desktop.enroll(self.directory, self.app)
        self.assertFalse(desktop.observe(self.directory, self.decision))
        self.pair()
        self.clock.return_value = (START+14*desktop.DAY)*1000000
        self.assertFalse(desktop.observe(self.directory, self.hook))
        self.assertEqual(1, len(list(report.read(self.path))))
        self.assertIn("无桌面样本", self.weekly())

    def test_unknown_sources_and_other_sessions_do_not_join(self):
        self.pair()
        for value in (self.cli, None, [], "secret", ""):
            self.assertFalse(desktop.observe(self.directory, hook_for(value, **self.hook)))
            self.assertFalse(desktop.observe(self.directory, {**self.decision, "conversation.id": value}))
        self.assertFalse(self.path.exists())
        obs.Journal(self.directory, "secret-project").record("codex", "user", "denied", self.app, "secret-call")
        obs.Journal(self.directory, "secret-project").record("hermes", "cli", "denied", self.app, "secret-call")
        self.assertIn("无桌面样本", self.weekly())
        desktop.observe(self.directory, self.hook)
        output = self.weekly()
        self.assertIn("明确人工拒绝 0", output)
        self.assertIn("只收到 Hook", output)
        self.assertNotIn("hermes/", output)
        self.assertNotIn("codex/", output)

    def test_one_canonical_session_and_no_urls_on_the_wire(self):
        self.pair()
        self.assertFalse(desktop.observe(self.directory, hook_for("codex://threads/" + self.app, **self.hook)))
        desktop.observe(self.directory, hook_for(self.app.upper(), **self.hook))
        desktop.observe(self.directory, self.decision)
        t, _ = self.totals()
        self.assertEqual((1, 1), (t["operations"], t["joined"]))
        self.assertIn("双端关联 1", self.weekly())

    def test_two_transports_alone_do_not_prove_linkage(self):
        self.pair()
        other = str(uuid.uuid4())
        desktop.enroll(self.directory, other, "two")
        desktop.observe(self.directory, self.hook)
        desktop.observe(self.directory, {**self.decision, "conversation.id": other})
        t, _ = self.totals()
        self.assertEqual((1, 1, 0), (t["hook_only"], t["telemetry_only"], t["joined"]))
        self.assertIn("没有同一操作", self.weekly())

    def test_hidden_input_warning_never_falls_back_to_visible_entry(self):
        def insecure(*args):
            warnings.warn("visible", desktop.getpass.GetPassWarning)
            return self.app

        with (contextlib.redirect_stdout(io.StringIO()) as output,
              patch.object(sys.stdin, "isatty", return_value=True),
              patch.object(sys.stdout, "isatty", return_value=True),
              patch.object(desktop.getpass, "getpass", side_effect=insecure),
              contextlib.redirect_stderr(io.StringIO())):
            rc = desktop.main(["pair", "--directory", str(self.directory), "--project", "sample"])
        self.assertEqual(output.getvalue(), "仅限本人指定的桌面会话。请勿在 Hermes 或 CLI 中复用同一会话。\n")
        self.assertNotEqual(0, rc)
        self.assertFalse(self.directory.exists())

    def test_two_projects_separate_same_call_and_category(self):
        self.pair()
        other = str(uuid.uuid4())
        desktop.enroll(self.directory, other, "another")
        for session in self.app, other:
            desktop.observe(self.directory, hook_for(session, **self.hook))
            desktop.observe(self.directory, {**self.decision, "conversation.id": session})
        totals, groups = self.totals()
        self.assertEqual((2, 2, 0), (totals["operations"], totals["approved"], totals["repeat"]))
        self.assertEqual({k[1] for k in groups}, {obs.digest("secret-project"), obs.digest("another")})

    def test_unlinked_callbacks_and_post_are_not_votes_or_results(self):
        self.pair()
        data = self.hook.copy()
        del data["tool_use_id"]
        desktop.observe(self.directory, data)
        desktop.observe(self.directory, dict(self.hook, hook_event_name="PostToolUse"))
        t, groups = self.totals()
        self.assertEqual((1, 1, 1), (t["operations"], t["unlinked_requests"], t["unknown"]))
        self.assertEqual(1, next(iter(groups.values()))["request_gaps"])
        self.assertEqual(0, t["timed"] + t["ok"] + t["approved"] + t["repeat"])
        self.assertIn("observed wait no sample", self.weekly())

    def test_weekly_origins_use_linked_evidence_without_changing_coverage(self):
        self.pair()
        desktop.observe(self.directory, dict(self.hook, hook_event_name="PreToolUse",
                                             tool_input=dict(sandbox_permissions="require_escalated")))
        desktop.observe(self.directory, self.hook)
        self.clock.return_value = (START+5000)*1000000
        self.deliver(self.decision, dict(self.decision, source="Config", call_id="auto"),
                     dict(self.decision, source="Config", decision="denied", call_id="block",
                          decision_source="sandbox"))
        raw = self.path.read_bytes()
        output = self.weekly()
        self.assertIn("打扰来源分布", output)
        self.assertIn("rule 0 | sandbox 1 | escalation 1 | unknown 0", output)
        self.assertIn("| 0/0/1/0 |", output)
        self.assertIn("| 0/1/0/0 |", output)
        self.assertIn("双端关联 1 · 仅 Hook 0 · 仅遥测 2", output)
        self.assertNotIn("secret", output + raw.decode())
        self.assertEqual(raw, self.path.read_bytes())

    def test_otlp_and_hook_join_without_retaining_any_raw_fields(self):
        self.pair()
        desktop.observe(self.directory, self.hook)
        self.clock.return_value = (START+5000)*1000000
        self.deliver(self.result, {**self.decision, "conversation.id": self.cli, "decision": "denied"},
                     self.decision, {"event.name": "codex.user_prompt", "prompt": "secret-text"})
        t, _ = self.totals()
        self.assertEqual((1, 1, 1, 0, 1000), (t["operations"], t["ok"], t["approved"], t["denied"], t["wait_ms"]))
        content = self.weekly()
        for path in self.directory.iterdir():
            content += path.read_text(encoding="utf-8")
            if os.name == "posix":
                self.assertEqual(0, path.stat().st_mode & 0o077)
        for token in (self.app, self.cli, "secret", "git push", str(self.root)):
            self.assertNotIn(token, content)
        row = next(report.read(self.path))
        self.assertFalse(obs.valid({**row, "prompt": "secret"}))
        self.assertFalse(obs.valid({**row, "source": "hook", "event": "approved"}))

    def deliver(self, *items):
        records = [{"timeUnixNano": str((START+1000)*1000000),
                    "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in data.items()]}
                   for data in items]
        body = json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}).encode()

        def consume(payload):
            for data, at, clock in obs.otlp_records(payload):
                desktop.observe(self.directory, data, at, clock)

        client, server = socket.socketpair()
        with client, server:
            client.settimeout(3)
            client.sendall(b"POST /v1/logs HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: "
                           + str(len(body)).encode()+b"\r\n\r\n"+body)
            obs.Receiver(server, ("127.0.0.1", 0), SimpleNamespace(consume=consume))
            self.assertIn(b" 200 ", client.recv(256))

    def test_same_turn_and_time_do_not_link_unnumbered_requests(self):
        self.pair()
        for call in ("one", "two"):
            data = dict(self.hook, turn_id="same-turn")
            del data["tool_use_id"]
            desktop.observe(self.directory, data)
            desktop.observe(self.directory, dict(data, hook_event_name="PreToolUse", tool_use_id=call))
        desktop.observe(self.directory, dict(self.decision, call_id="one"), START, "event")
        desktop.observe(self.directory, dict(self.hook, hook_event_name="PostToolUse", tool_use_id="two"),
                        START+900000)
        self.clock.return_value = (START+910000)*1000000
        t, _ = self.totals()
        self.assertEqual((2, 2, 0, 1, 0, 0), (t["operations"], t["unlinked_requests"], t["requests"],
                         t["approved"], t["request_user"], t["timed"]))
        self.assertEqual((1, 900000), (t["spans"], t["max_span_ms"]))

    def test_long_intervals_require_a_unique_ordered_pair_and_are_not_wait(self):
        self.pair()
        for call, times in (("short", [0, 299999]), ("long", [0, 300000]),
                            ("reverse", [300000, 0]), ("duplicate", [0, 400000, 450000])):
            for i, offset in enumerate(times):
                event = "PostToolUse" if i else "PreToolUse"
                desktop.observe(self.directory, dict(self.hook, hook_event_name=event, tool_use_id=call),
                                START + offset)
        self.clock.return_value = (START + 500000) * 1000000
        t, _ = self.totals()
        self.assertEqual((2, 1, 300000, 0, 0), (t["spans"], t["spans_ge_5m"], t["max_span_ms"],
                                                 t["timed"], t["wait_ms"]))

    def test_approval_coverage_distinct_from_joined_results(self):
        self.pair()
        for i in range(5):
            desktop.observe(self.directory, dict(self.hook, tool_use_id=str(i)))
        for i, source in enumerate(("User", "Config", "AutomatedReviewer", "User")):
            desktop.observe(self.directory, dict(self.decision, call_id=str(i), source=source), START, "event")
        desktop.observe(self.directory, dict(self.decision, call_id="3", decision="denied"), START, "event")
        desktop.observe(self.directory, dict(self.result, call_id="4"))
        desktop.observe(self.directory, dict(self.result, call_id="4", success=False))
        t, _ = self.totals()
        self.assertEqual((5, 5, 1, 2, 2), (t["joined"], t["requests"], t["request_user"],
                         t["request_automatic"], t["request_unresolved"]))
        self.assertEqual((1, 0, 0, 1), (t["result_conflict"], t["ok"], t["error"], t["timed"]))

    def test_metadata_exact_join_no_raw_data_no_guessed_decision(self):
        # The child interpreter uses wall time and does not inherit the parent's patched clock.
        self.clock.return_value = (int(time.time()*1000)-2000)*1000000
        self.pair()
        for call in "abcde":
            desktop.observe(self.directory, dict(self.hook, hook_event_name="PostToolUse", tool_use_id=call))
        desktop.observe(self.directory, dict(self.decision, call_id="b"))
        raw = self.path.read_bytes()

        def row(call, code, status="failed", thread=None):
            return json.dumps(dict(threadId=thread or self.app, id=call, status=status, exitCode=code))

        lines = [row("a", 0, "completed"), row("a", 0, "completed"), row("b", 1), row("c", None),
                 row("d", 0, "completed"), row("d", 1), row("e", 0, "completed", self.cli), row("unknown", 1)]
        data = "\n".join(lines)
        results = desktop.execution_index(self.directory, io.BytesIO(data.encode()))
        t, _ = report.summarize(report.read(self.path), desktop.now()+1, executions=results)
        self.assertEqual((1, 1, 1, 1, 1), tuple(t[k] for k in
                         ("exit_zero", "exit_nonzero", "failed_no_exit", "exit_conflict", "exit_missing")))
        self.assertEqual((5, 1, 0, 0, 0), (t["operations"], t["approved"], t["denied"], t["timed"], t["error"]))
        result = self.run_cli("report", "--executions-stdin", payload=data)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("zero exit code 1", result.stdout)
        for token in (self.app, self.cli, "secret-call", "threadId"):
            self.assertNotIn(token, result.stdout + result.stderr)
        self.assertEqual(raw, self.path.read_bytes())

    def test_metadata_rejects_payloads_bools_and_malformed_records(self):
        self.pair()
        row = dict(threadId=self.app, id="one", status="failed", exitCode=1)
        for bad in (dict(row, exitCode=True), dict(row, command="private-input"), dict(row, id=""),
                    dict(row, status="secret"), dict(row, status="completed"), dict(row, exitCode=0)):
            with self.assertRaises(ValueError):
                desktop.execution_index(self.directory, io.BytesIO(json.dumps(bad).encode()))
        completed = json.dumps(dict(row, status="completed", exitCode=0))
        for duplicate in ('"exitCode":1', '"id":"other"', '"status":"failed"'):
            with self.assertRaises(ValueError):
                desktop.execution_index(self.directory, io.BytesIO(('{' + duplicate + ',' + completed[1:]).encode()))
        self.assertFalse(self.path.exists())

    def test_statistics_do_not_infer_user_wait_or_decisions(self):
        self.pair()
        for i, source in enumerate(("Config", "AutomatedReviewer", "User", "User", "other")):
            desktop.observe(self.directory, dict(self.hook, tool_use_id=str(i)))
            data = dict(self.decision, call_id=str(i), source=source)
            desktop.observe(self.directory, data, START+1000, "received" if i == 2 else "event")
            if i == 3:
                desktop.observe(self.directory, data, START+1500, "event")
        self.clock.return_value = (START+2000)*1000000
        t, _ = self.totals()
        self.assertEqual((5, 1, 1, 2, 1, 0), (t["operations"], t["config_decisions"],
                         t["reviewer_decisions"], t["approved"], t["unknown"], t["timed"]))

    def test_windows_never_enables_desktop_shell_hook(self):
        with (patch.object(desktop, "os", SimpleNamespace(name="nt")),
              patch.object(obs, "read_hook", side_effect=AssertionError),
              contextlib.redirect_stdout(io.StringIO()) as out):
            with self.assertRaises(ValueError):
                desktop.preview(self.directory, 4318)
            self.assertEqual(0, desktop.main(["hook", "--directory", str(self.directory)]))
            self.assertEqual("", out.getvalue())
        self.assertFalse(self.directory.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX hook shell quoting")
    def test_preview_works_in_disposable_directory_without_trusting_anything(self):
        result = self.run_cli("preview")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertFalse(self.directory.exists())
        hooks, _ = json.JSONDecoder().raw_decode(result.stdout.split("\n", 1)[1])
        self.assertEqual(set(obs.HOOK_EVENTS), set(hooks["hooks"]))
        command = hooks["hooks"]["PermissionRequest"][0]["hooks"][0]["command"]
        with patch.object(desktop, "now", return_value=int(time.time()*1000)-2000):
            self.pair()
        p = subprocess.run(shlex.split(command), cwd=self.root, env=self.env, input=json.dumps(self.hook),
                           text=True, capture_output=True, timeout=10, encoding="utf-8")
        self.assertEqual((0, "", ""), (p.returncode, p.stdout, p.stderr))
        self.assertEqual(["request"], [r["event"] for r in report.read(self.path)])
        for body in ("{", json.dumps(self.decision), json.dumps({**self.hook, "pad": "a" * 1048576})):
            result = self.run_cli("hook", payload=body)
            self.assertEqual((0, ""), (result.returncode, result.stdout))
        self.assertEqual(1, len(list(report.read(self.path))))

    def test_invalid_or_linked_enrollment_fails_closed(self):
        self.pair()
        path = self.directory / desktop.PAIR_FILE
        path.write_bytes(b"not json")
        with self.assertRaises(ValueError):
            desktop.observe(self.directory, self.hook)
        self.assertFalse(self.path.exists())
        with self.subTest(kind="symlink"):
            path.rename(self.root / "original")
            symlink(path, self.root / "original")
            with self.assertRaises(ValueError):
                desktop.observe(self.directory, self.hook)
            self.assertFalse(self.path.exists())


class WorkspacePilotTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "work"
        self.project = self.workspace / "Projects" / "example"
        self.excluded = self.project / "probes"
        self.excluded.mkdir(parents=True)
        self.base = self.root / "pilot"
        self.selected, self.other = self.base / "desktop", self.base / "unattributed"
        for path in (self.base, self.selected, self.other):
            path.mkdir(mode=0o700)
        self.app, self.unknown = str(uuid.uuid4()), str(uuid.uuid4())
        clock = patch.object(desktop, "now", return_value=START)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        desktop.enroll(self.selected, self.app, "chosen", days=1)
        self.event = dict(hook_event_name="PermissionRequest",
                          tool_name="Bash", tool_input={"command": "git push private-arg"},
                          cwd=str(self.workspace), transcript_path="private-text")

    def send(self, days=14, thread=None, **changes):
        event = hook_for(self.app if thread is None else thread, **self.event)
        return desktop.workspace_hook(self.workspace, self.base, {**event, **changes},
                                      START, START + days * desktop.DAY, exclude=(self.excluded,))

    def test_root_and_independent_project_route_once_without_raw_fields(self):
        self.assertTrue(self.send())
        self.assertTrue(self.send(thread=self.unknown, cwd=str(self.project), tool_use_id="private-id"))
        for dest, platform, name, event in ((self.selected, obs.DESKTOP, "chosen", "request_gap"),
                                            (self.other, "codex", "example", "request")):
            path = dest / obs.FILE
            row, = report.read(path)
            self.assertTrue(obs.valid(row))
            self.assertEqual((platform, obs.digest(name), event), (row["platform"], row["project"], row["event"]))
            for part in (self.app, self.unknown, str(self.root), "private-", "git push", name):
                self.assertNotIn(part, path.read_text(encoding="utf-8"))

    def test_scope_and_sources_fail_closed(self):
        for path in (None, "", "relative", str(self.root), str(self.workspace)+"2", str(self.excluded),
                     str(self.project / "missing")):
            self.assertFalse(self.send(cwd=path))
        for changes in ({"session_id": None}, {"tool_name": "apply_patch"}, {"event.name": "codex.tool_result"},
                        {"hook_event_name": "Stop"}, {"tool_input": {"cmd": "echo APK_CONTROL"}},
                        {"tool_input": {"command": "echo APK_ASK"}}):
            self.assertFalse(self.send(**changes))
        with self.assertRaises(ValueError):
            self.send(cwd=str(self.workspace / ".."))
        with self.subTest(kind="symlink"):
            link = self.workspace / "redirect"
            symlink(link, self.root, target_is_directory=True)
            with self.assertRaises(ValueError):
                self.send(cwd=str(link))
        self.assertFalse(list(self.base.glob("*/permissions.jsonl")))

    def test_revocation_expiry_and_missing_selections_never_fall_back(self):
        self.assertFalse(self.send(days=15))
        self.clock.return_value = START + desktop.DAY
        self.assertFalse(self.send())
        self.clock.return_value = START + 100
        desktop.enroll(self.selected, self.app)
        self.assertFalse(self.send())
        self.clock.return_value = START + 14 * desktop.DAY
        self.assertFalse(self.send(thread=self.unknown))
        self.clock.return_value = START - 1
        self.assertFalse(self.send(thread=self.unknown))
        self.clock.return_value = START
        (self.selected / desktop.PAIR_FILE).rename(self.selected / "stopped")
        self.assertFalse(self.send(thread=self.unknown))
        self.assertFalse(list(self.base.glob("*/permissions.jsonl")))


if __name__ == "__main__":
    unittest.main()
