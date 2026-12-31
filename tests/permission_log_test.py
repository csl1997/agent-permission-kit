"""Offline behavior and privacy checks for the opt-in adapters and weekly report."""

import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __package__:
    from .cli_runner import isolated_env, symlink
else:
    from cli_runner import isolated_env, symlink

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import apk_observe as obs
import permission_report as report

END = 1900000000000
BEGIN = END - report.WEEK


def packet(*events):
    records = [{"timeUnixNano": str((BEGIN + 1000) * 1_000_000),
                "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in event.items()]}
               for event in events]
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": records}]}]}


class ObservationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "log"
        self.log = obs.Journal(self.folder, "secret-project")
        self.env = isolated_env(dict(HOME=temp.name, APK_PROJECT="secret-project", APK_LOG_DIR=str(self.folder)))
        self.ids = dict(session_id="<secret-session>", tool_call_id="secret-call", surface="cli")
        self.codex = {"conversation.id": "<secret-session>", "call_id": "secret-call",
                      "event.name": "codex.tool_decision", "tool_name": "exec_command"}

    def rows(self):
        return list(report.read(self.log.path))

    def test_windows_executable_forms_keep_no_arguments(self):
        for text, category in (
            (r"C:\tools\python.exe -B -m unittest", "routine_build_test"),
            (r'"D:\tool kit\Python3.13.EXE" private.py', "python_run"),
            (r"C:\bin\git.exe push origin", "git_push"),
            (r"C:\bin\git.exe add private", "git_stage"),
            ("git.exe status", "routine_git_read"),
            ("python.exe.bak -m pytest", "other"),
        ):
            with self.subTest(category=category):
                self.assertEqual(category, obs.classify(obs.DEFAULTS, "shell", text))
        custom = {"release": {"command_prefixes": [(r"C:\bin\git.exe", "push")]}}
        self.assertEqual(obs.category_id("release"), obs.classify(custom, "shell", r"C:\bin\git.exe push"))

    def cli(self, *args, data="", enabled=True):
        return subprocess.run([sys.executable, "-B", str(ROOT / "tools" / args[0]), *args[1:]],
                              env=self.env if enabled else isolated_env({"HOME": self.env["HOME"]}),
                              input=data, capture_output=True, text=True, cwd=self.env["HOME"], encoding="utf-8")

    def test_off_by_default_and_hook_failures_never_decide(self):
        for enabled in (False, True):
            p = self.cli("apk_observe.py", "hook", data="bad-secret", enabled=enabled)
            self.assertEqual((p.returncode, p.stdout), (0, ""))
            self.assertNotIn("secret", p.stderr)
            self.assertFalse(self.folder.exists())
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(obs.Journal.enabled())
            obs.codex(None, {})
            obs.hermes(None, "post_approval_response", {})
            self.assertFalse(self.folder.exists())

    def test_origin_is_optional_and_closed_on_both_journal_versions(self):
        old = dict(v=1, at=BEGIN, platform="codex", project=self.log.project, op=obs.digest("old"),
                   source="hook", event="request", category="other")
        desktop = dict(old, v=2, platform=obs.DESKTOP, clock="received")
        for row in (old, desktop):
            self.assertTrue(obs.valid(row))
            for label in ("rule", "sandbox", "escalation", "unknown"):
                self.assertTrue(obs.valid(dict(row, origin=label)))
            for bad in (None, True, 1, {}, ["rule"], "", "RULE", "rule secret", "other"):
                self.assertFalse(obs.valid(dict(row, origin=bad)))
            self.assertFalse(obs.valid(dict(row, origin="rule", justification="secret")))
        totals, _ = report.summarize([old, desktop, dict(old, origin="secret")], END)
        self.assertEqual((2, 2, 1), (totals["operations"], totals["origin_unknown"], totals["invalid"]))
        self.assertNotIn("secret", report.render([dict(old, origin="secret")], END))
        with self.assertRaises(ValueError):
            self.log.record("codex", "hook", "request", "s", "c", origin="secret")
        self.assertFalse(self.log.path.exists())

    def test_codex_origin_requires_explicit_structured_evidence(self):
        bait = "sandbox require_escalated prefix_rule secret-sentinel"
        hook = dict(hook_event_name="PermissionRequest", tool_name="Bash")
        hook[obs.HOOK_THREAD_FIELD] = self.ids["session_id"]
        args = dict(command=bait, justification=bait)
        for i, fields in enumerate([
            dict(tool_input=dict(args, sandbox_permissions="require_escalated")),
            dict(tool_input=args, approval_source="prefix_rule"),
            dict(tool_input=args, sandbox_denied=True),
            dict(tool_input=dict(args, sandbox_permissions="use_default"), prompt=bait,
                 approval_source=bait, origin="rule", sandbox_denied="true"),
            dict(tool_input=args, approval_source=[], escalation=True),
            dict(tool_input=args, approval_source="rule", sandbox_denied=True),
            dict(tool_name="mcp__sample", tool_input=dict(args, sandbox_permissions="require_escalated")),
            dict(tool_input=dict(args, sandbox_permissions="sandbox_restricted")),
        ]):
            obs.codex(self.log, dict(hook, tool_use_id=str(i), **fields), BEGIN)
        decision = dict(self.codex, decision="denied", source="Config")
        obs.otlp(self.log, packet(dict(decision, decision_source="deny_rule"),
                                  dict(decision, call_id="boundary", decision_source="sandbox"),
                                  dict(decision, call_id="other", justification=bait, output=bait)))
        rows = self.rows()
        self.assertEqual([r["origin"] for r in rows],
                         ["escalation", "rule", "sandbox", "unknown", "escalation", "unknown",
                          "unknown", "sandbox", "rule", "sandbox", "unknown"])
        self.assertTrue(all(set(row) == obs.BASE_FIELDS | {"origin"} for row in rows))
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8") + report.render(rows, END))

    def test_hermes_approval_origins_are_separate_from_the_channel(self):
        hooks = {}
        plugin = runpy.run_path(str(ROOT / "templates/hermes-observer/__init__.py"))
        with patch.dict(os.environ, self.env, clear=True):
            plugin["register"](SimpleNamespace(register_hook=hooks.__setitem__))
        for i, fields in enumerate([dict(pattern_key="apk-secret"), dict(surface="pre_tool_call"),
                                    dict(surface="gateway", pattern_key="secret-apk-rule"),
                                    dict(pattern_key=None, rule_key="apk-secret")]):
            data = dict(self.ids, tool_call_id=str(i), command="sandbox secret", **fields)
            self.assertIsNone(hooks["pre_approval_request"](**data))
            self.assertIsNone(hooks["post_approval_response"](**data, choice="once"))
        rows = self.rows()
        self.assertEqual([r["origin"] for r in rows], ["rule"]*4 + ["unknown"]*2 + ["rule"]*2)
        self.assertEqual([r["source"] for r in rows[::2]], ["cli", "other", "gateway", "cli"])
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8") + report.render(rows, rows[-1]["at"]+1))

    def test_origin_counts_only_interrupted_operations_once(self):
        def record(call, source, event, origin="unknown"):
            self.log.record("codex", source, event, "s", call, at=BEGIN, origin=origin)

        record("one", "hook", "start", "escalation")
        record("one", "hook", "request")
        record("one", "user", "approved")
        record("one", "hook", "finish")
        record("two", "config", "auto", "rule")
        record("three", "config", "blocked", "rule")
        record("four", "user", "denied", "sandbox")
        record("five", "hook", "request", "rule")
        record("five", "user", "approved", "sandbox")
        record("six", "hook", "request")
        record("six", "reviewer", "auto")
        record(None, "hook", "request", "rule")
        record("seven", "hook", "start", "sandbox")
        self.log.record("hermes", "gateway", "shared", "s", "eight", at=BEGIN, origin="rule")
        rows = self.rows()
        rows += rows[::-1]
        totals, groups = report.summarize(rows, END)
        for counts in (totals, groups["codex", self.log.project, "unclassified"]):
            self.assertEqual([counts["origin_" + label] for label in ("rule", "sandbox", "escalation", "unknown")],
                             [1, 1, 1, 2])
        output = report.render(rows, END)
        self.assertIn("rule 1 | sandbox 1 | escalation 1 | unknown 2", output)
        self.assertIn("| 1/1/1/2 |", output)

    def test_decision_and_result_join_out_of_order_without_storing_payloads(self):
        result = {**self.codex, "event.name": "codex.tool_result", "success": "false",
                  "arguments": json.dumps({"cmd": "git push secret-target"}), "output": "secret-output"}
        decision = dict(self.codex, decision="approved_for_session", source="User")
        obs.otlp(self.log, packet(result, decision, decision, {"event.name": "codex.user_prompt"}))
        obs.codex(self.log, dict(hook_event_name="PermissionRequest", session_id="<secret-session>",
                                tool_use_id="secret-call", tool_input={"command": "git push secret"}), BEGIN)
        t, groups = report.summarize(self.rows(), END)
        self.assertEqual((t["operations"], t["approved"], t["error"], t["wait_ms"]), (1, 1, 1, 1000))
        self.assertEqual(next(iter(groups))[2], "git_push")
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))
        if os.name == "posix":
            self.assertEqual(self.log.path.stat().st_mode & 0o077, 0)

    def test_otlp_zero_times_do_not_drop_a_call_from_the_weekly_report(self):
        decision = dict(self.codex, decision="approved", source="User")
        result = {**self.codex, "event.name": "codex.tool_result", "success": "true",
                  "arguments": json.dumps({"cmd": "git status -- secret-file"})}
        payload = packet(decision, result)
        records = payload["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        records[0].update(timeUnixNano="0", observedTimeUnixNano=str((BEGIN + 10) * 1_000_000))
        records[1].update(timeUnixNano=0, observedTimeUnixNano="0")
        with patch.object(obs.time, "time_ns", return_value=(BEGIN + 20) * 1_000_000):
            obs.otlp(self.log, payload)
        self.assertEqual([r["at"] for r in self.rows()], [BEGIN + 10, BEGIN + 20])
        totals, groups = report.summarize(self.rows(), END)
        self.assertEqual((totals["operations"], totals["approved"], totals["ok"]), (1, 1, 1))
        self.assertEqual(next(iter(groups))[2], "routine_git_read")
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))

    def test_otlp_timestamp_precedence_and_missing_fields(self):
        source = (BEGIN + 1) * 1_000_000 + 999_999
        observed = (BEGIN + 2) * 1_000_000
        received = (BEGIN + 3) * 1_000_000
        cases = [(str(source), observed, 1), (source, "0", 1), ("0", observed, 2),
                 (0, str(observed), 2), (None, str(observed), 2), ("0", None, 3),
                 ("0", "0", 3), (0, 0, 3), (None, None, 3)]
        for i, (event_ns, observed_ns, offset) in enumerate(cases):
            with self.subTest(event_ns=event_ns, observed_ns=observed_ns):
                payload = packet(dict(self.codex, call_id=str(i), source="Config", decision="approved"))
                record = payload["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
                del record["timeUnixNano"]
                if event_ns is not None:
                    record["timeUnixNano"] = event_ns
                if observed_ns is not None:
                    record["observedTimeUnixNano"] = observed_ns
                with patch.object(obs.time, "time_ns", return_value=received):
                    obs.otlp(self.log, payload)
                self.assertEqual(self.rows()[-1]["at"], BEGIN + offset)

    def test_codex_sources_and_no_inferred_success(self):
        cases = [("Config", "approved", "auto"), ("User", "denied", "denied"),
                 ("AutomatedReviewer", "denied", "blocked"), ("User", "abort", "cancelled"),
                 (None, "approved", "unknown"), ("User", "timed_out", "timeout")]
        for i, (source, choice, _) in enumerate(cases):
            obs.codex(self.log, dict(self.codex, call_id=str(i), source=source, decision=choice), BEGIN)
        self.assertEqual([r["event"] for r in self.rows()], [x[2] for x in cases])
        obs.codex(self.log, dict(hook_event_name="PostToolUse", session_id="<thread>",
                                tool_use_id="x", tool_response="secret"), BEGIN)
        obs.codex(self.log, dict(hook_event_name="PermissionRequest", session_id="<thread>"), BEGIN)
        t, _ = report.summarize(self.rows(), END)
        self.assertEqual((t["ok"], t["unlinked"], t["unknown"]), (0, 1, 2))
        self.assertEqual(report.rate(t["approved"], t["approved"]+t["denied"]), "0/1 (0.0%)")

    def test_hermes_plugin_is_passive_and_distinguishes_sources(self):
        hooks = {}
        plugin = runpy.run_path(str(ROOT / "templates/hermes-observer/__init__.py"))
        with patch.dict(os.environ, self.env, clear=True):
            plugin["register"](SimpleNamespace(register_hook=hooks.__setitem__))
        for i, extra in enumerate([dict(choice="once"), dict(choice="deny", surface="gateway"),
                                   dict(choice="cancelled"), dict(choice="timeout"),
                                   dict(choice="smart_approve", surface="smart", decided_by="aux_llm"),
                                   dict(choice="session", coalesced=True), dict(choice="notify_failed")]):
            data = {**self.ids, "tool_call_id": str(i), "command": "git push secret", **extra}
            self.assertIsNone(hooks["pre_approval_request"](**data))
            self.assertIsNone(hooks["post_approval_response"](**data))
        hooks["post_tool_call"](**dict(self.ids, tool_call_id="0"), result="secret", status="error")
        with patch.object(obs.Journal, "record", side_effect=OSError("secret")):
            with self.assertLogs(level="WARNING") as messages:
                self.assertIsNone(hooks["on_tool_start"](**self.ids))
            self.assertNotIn("secret", str(messages.output))
        t, _ = report.summarize(self.rows(), self.rows()[-1]["at"]+1)
        self.assertEqual(t["operations"], 7)
        for k in ("approved", "denied", "shared", "error", "cancelled", "timeout", "danger_auto", "unknown"):
            self.assertEqual(t[k], 1, k)
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))

    def test_config_changes_metadata_only(self):
        config = self.folder.parent / "policy.toml"
        config.write_text('mode="normal"\nworkspaces=["."]\n[dangerous_categories.secret]\n'
                          'matchers={tools=["private-tool"],command_prefixes=[["deploy"]]}\n', encoding="utf-8", newline="\n")
        with patch.dict(os.environ, dict(self.env, APK_POLICY=str(config)), clear=True):
            log = obs.Journal.enabled()
        self.assertEqual(obs.classify(log.cats, "terminal", "git push"), "other")
        self.assertEqual(obs.classify(log.cats, "terminal", "deploy secret"),
                         obs.classify(log.cats, "private-tool", ""))
        log.record("hermes", "smart", "auto", "s", "a", "private-tool", at=BEGIN)
        self.assertEqual(report.summarize(self.rows(), END)[0]["danger_auto"], 1)
        self.assertNotIn("secret", log.path.read_text(encoding="utf-8"))

    def test_display_names_are_local_and_never_rewrite_the_journal(self):
        policy = self.folder.parent / "private.toml"
        policy.write_text('mode="normal"\nworkspaces=["."]\n[dangerous_categories.git_commit]\n'
                          'matchers.command_prefixes=[["git","commit"]]\n'
                          '[dangerous_categories.dependencies]\nmatchers.tools=["secret-installer"]\n', encoding="utf-8", newline="\n")
        self.env.update(APK_POLICY=str(policy), APK_PROJECT="sample-app")
        with patch.dict(os.environ, self.env, clear=True):
            log = obs.Journal.enabled()
        at = 1735689600000  # 2025-01-01 UTC
        window = ("--end", "2025-01-02")
        log.record("codex", "user", "approved", "s", "a", command="git commit -m secret", at=at)
        log.record("codex", "user", "denied", "s", "b", tool="secret-installer", at=at)
        raw = log.path.read_bytes()
        for key in (b"sample-app", b"git_commit", b"dependencies", b"secret", b"git commit"):
            self.assertNotIn(key, raw)
        out = self.cli("permission_report.py", *window)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("codex/sample-app/git_commit", out.stdout)
        self.assertIn("codex/sample-app/dependencies", out.stdout)
        self.assertNotIn("secret", out.stdout)
        other = self.folder.parent / "other.toml"
        other.write_text('mode="normal"\nworkspaces=["."]\n', encoding="utf-8", newline="\n")
        result = self.cli("permission_report.py", *window, "--policy", str(other), "--project", "wrong")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("git_commit", "dependencies"):
            self.assertIn(f"codex/{log.project[:8]}/custom-{obs.digest(name)[:12]}", result.stdout)
        self.env.update(APK_POLICY=str(other), APK_PROJECT="wrong")
        result = self.cli("permission_report.py", *window, "--policy", str(policy), "--project", "sample-app")
        self.assertEqual(result.stdout, out.stdout)
        self.assertEqual(log.path.read_bytes(), raw)

    def test_labels_require_full_hash_and_safe_input(self):
        bad = "bad|alias\n\x1b[1m"
        log = obs.Journal(self.folder, bad)
        log.record("codex", "user", "approved", "s", "1", command="git status", at=BEGIN)
        row = self.rows()[0]
        similar = obs.digest("sample-app")[:8] + "0"*16
        rendered = report.render([row, dict(row, project=similar)], END, project="sample-app")
        self.assertNotIn("sample-app", rendered)
        self.assertIn(f"codex/{similar[:8]}/", rendered)
        self.assertNotIn("bad|", report.render([row], END, project=bad))
        result = self.cli("permission_report.py", "--policy", "missing-secret.toml")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("secret", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_custom_name_does_not_merge_with_a_routine_bucket(self):
        policy = self.folder.parent / "policy.toml"
        policy.write_text('mode="normal"\nworkspaces=["."]\n[dangerous_categories.routine_git_read]\n'
                          'matchers.command_prefixes=[["git","diff"]]\n', encoding="utf-8", newline="\n")
        log = obs.Journal(self.folder, "sample", obs.policy_categories(policy))
        log.record("codex", "config", "auto", "s", "1", command="git diff", at=BEGIN)
        log.record("codex", "config", "auto", "s", "2", command="git status", at=BEGIN)
        output = report.render(self.rows(), END, policy=policy)
        self.assertIn("/custom:routine_git_read | 1 |", output)
        self.assertIn("/routine_git_read | 1 |", output)
        self.assertIn("(dangerous 1)", output)

    def test_routine_presets_follow_policy_and_only_emit_fixed_categories(self):
        for cmd in ("git status -s", "git log", "git diff", "git show", "ls", "cat file", "rg word"):
            self.assertEqual(obs.classify({}, "terminal", cmd), "routine_git_read", cmd)
        for cmd in ("pytest -q", "python3 -m unittest discover", "npm test", "make test"):
            self.assertEqual(obs.classify({}, "terminal", cmd), "routine_build_test", cmd)
        for cmd in ("git statusx", "npm install", "make", "git diff && echo x"):
            self.assertEqual(obs.classify({}, "terminal", cmd), "other", cmd)
        custom = {"checks": {"command_prefixes": [("npm", "test")]}}
        self.assertEqual(obs.classify(custom, "terminal", "npm test"), "custom-" + obs.digest("checks")[:12])
        self.assertEqual(obs.classify(obs.DEFAULTS, "terminal", "git push"), "git_push")
        self.log.record("codex", "user", "approved", "s", "1", command="rg secret-arg", at=BEGIN)
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))
        self.assertFalse(obs.valid(dict(self.rows()[0], category="routine_arbitrary")))

    def test_approval_shapes_keep_documents_python_and_shell_distinct(self):
        examples = [
            ("cat > README.md <<'DOC'\nsecret isn't a command\nDOC", "document_write"),
            ("cd sub/dir || exit 1\ncat >> 'secret Install.MD' <<'DOC'\nsecret\nDOC", "document_write"),
            ("/bin/bash -c 'cat > guide.txt <<EOF\nsecret\nEOF'", "document_write"),
            ("cat secret > report.json", "redirect_write"),
            ("python3 -I -B - <<'PY'\nprint('secret')\nPY", "python_run"),
            ("/usr/bin/python3.11 secret.py", "python_run"),
            ("python3 -B -m unittest discover", "routine_build_test"),
            ("git add -- secret", "git_stage"),
            ("/bin/bash -lc 'git push secret'", "git_push"),
            ("cat > notes.md <<EOF\nsecret\nEOF\nrm secret", "shell_script"),
            ("bash -c 'cat secret && echo more'", "shell_script"),
        ]
        for i, (command, expected) in enumerate(examples):
            obs.codex(self.log, dict(hook_event_name="PermissionRequest", session_id="<thread>",
                                    tool_name="Bash", tool_input={"command": command}), BEGIN+i)
            self.assertEqual(expected, self.rows()[-1]["category"], command)
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))
        totals, groups = report.summarize(self.rows(), END)
        self.assertEqual((len(examples), 0, 0), (totals["unlinked_requests"], totals["operations"], totals["repeat"]))
        self.assertEqual(groups["codex", self.log.project, "document_write"]["request_gaps"], 3)
        self.assertTrue(all(obs.valid(r) for r in self.rows()))

    def test_shape_labels_never_claim_simple_reads_or_override_policy(self):
        for cmd in ("cat '>' README.md", 'cat ">>" file.json', "cat file # > README.md",
                    "cat file #>secret.log", "cat > guide.md '<<' END\nsecret\nEND"):
            self.assertEqual("shell_script", obs.classify({}, "Bash", cmd), cmd)
        for cmd in ("cat -- 'not > a file.md'", "cat > x.md && rm file", "cat > $(secret).md",
                    "cat > x.md <<EOF\nmissing end", "cat > a.md 2> another", "cat <file > a.md | sh"):
            self.assertNotIn(obs.classify({}, "Bash", cmd), {"routine_git_read", "document_write"})
        custom = {"publish": {"command_prefixes": [("python3",)]}}
        self.assertEqual(obs.category_id("publish"), obs.classify(custom, "Bash", "python3 secret.py"))
        self.assertEqual("routine_git_read", obs.classify({}, "Bash", "cat README.md"))
        self.assertEqual("other", obs.classify({}, "Bash", "pythons secret"))
        self.assertEqual("unclassified", obs.classify({}, "Bash", None))

    def test_full_trial_uses_one_window_and_keeps_gaps_separate(self):
        self.log.record("codex", "hook", "start", "s", "one", at=BEGIN-1)
        self.log.record("codex", "hook", "finish", "s", "one", at=BEGIN+1)
        for i in range(2):
            self.log.record("codex", "hook", "request", "s", None, command="python3 a.py", at=BEGIN+i)
        self.assertEqual(0, report.summarize(self.rows(), END)[0]["operations"])
        totals, _ = report.summarize(self.rows(), END, days=14)
        self.assertEqual((1, 2, 0), (totals["operations"], totals["unlinked_requests"], totals["repeat"]))
        self.assertIn("repeated review category no sample", report.render(self.rows(), END, days=14))
        with self.assertRaises(ValueError):
            report.summarize(self.rows(), END, days=15)

    def test_repeats_count_distinct_prompts_per_routine_not_dangerous_auto(self):
        for cmd in ("git status", "pytest", "unknown-command"):
            for i, event in enumerate(("approved", "approved", "denied", "auto")):
                self.log.record("codex", "user" if event != "auto" else "config", event, "s",
                                cmd+str(i), command=cmd, at=BEGIN)
        # Duplicate delivery, a different project and a different platform are not repeats.
        self.log.record("codex", "user", "approved", "s", "pytest0", command="pytest", at=BEGIN)
        obs.Journal(self.folder, "second").record("codex", "user", "approved", "s", "t",
                                                  command="pytest", at=BEGIN)
        self.log.record("hermes", "cli", "request", "s", "t", command="pytest", at=BEGIN)
        self.log.record("codex", "config", "auto", "s", "push", command="git push", at=BEGIN)
        totals, groups = report.summarize(self.rows(), END)
        for bucket in ("routine_git_read", "routine_build_test"):
            self.assertEqual(groups["codex", self.log.project, bucket]["repeat"], 2)
        self.assertEqual(groups["codex", self.log.project, "other"]["repeat"], 0)
        self.assertEqual((totals["repeat"], totals["auto"], totals["danger_auto"]), (4, 4, 1))

    def test_window_missing_data_conflict_and_project_isolation(self):
        for i, at in enumerate((BEGIN-1, BEGIN, END-1, END)):
            self.log.record("hermes", "cli", "request", "s", str(i), command="git push", at=at)
        for event in ("approved", "denied"):
            self.log.record("hermes", "cli", event, "s", "1", at=BEGIN+42)
        other = obs.Journal(self.folder, "other-project")
        other.record("hermes", "cli", "timeout", "s", "1", at=BEGIN)
        with self.log.path.open("ab") as f:
            f.write(b'{"event":"secret"}\n\xff\n{"partial"')
        t, groups = report.summarize(self.rows(), END)
        self.assertEqual((t["invalid"], t["operations"], t["unknown"], t["repeat"]), (3, 3, 2, 1))
        self.assertEqual(len(groups), 2)
        output = report.render(self.rows(), END)
        self.assertIn("human approval no sample", output)
        self.assertNotIn("secret", output)

    def test_task_results_independent_of_tool_status(self):
        for task, status in (("a", "completed"), ("a", "completed"), ("b", "failed")):
            p = self.cli("apk_observe.py", "task", "hermes", status, task)
            self.assertEqual(p.returncode, 0, p.stderr)
        out = self.cli("permission_report.py")
        self.assertIn("task completion (explicit) 1/2 (50.0%)", out.stdout)
        self.assertIn("Operations 0", out.stdout)

    def test_coalesced_wait_can_fall_through_to_a_real_prompt(self):
        # A single-use grant belongs only to the leader. The follower asks again.
        obs.hermes(self.log, "pre_approval_request", dict(self.ids, coalesced=True))
        obs.hermes(self.log, "pre_approval_request", self.ids)
        obs.hermes(self.log, "post_approval_response", dict(self.ids, choice="deny"))
        obs.hermes(self.log, "post_approval_response",
                   dict(self.ids, coalesced=True, choice="cancelled", tool_call_id="other"))
        t, _ = report.summarize(self.rows(), self.rows()[-1]["at"]+1)
        self.assertEqual((t["denied"], t["shared"], t["prompts"], t["cancelled"]), (1, 0, 1, 1))

    def test_smart_denial_followed_by_owner_override(self):
        obs.hermes(self.log, "post_approval_response",
                   dict(self.ids, surface="smart", choice="smart_deny", decided_by="aux_llm"))
        obs.hermes(self.log, "pre_approval_request", self.ids)
        obs.hermes(self.log, "post_approval_response", dict(self.ids, choice="once"))
        obs.hermes(self.log, "post_tool_call", dict(self.ids, status="ok"))
        t, _ = report.summarize(self.rows(), self.rows()[-1]["at"]+1)
        self.assertEqual((t["approved"], t["blocked"], t["operations"], t["ok"]), (1, 0, 1, 1))

    def test_auto_share_does_not_count_cancellation_or_missing_answers(self):
        for i, event in enumerate(("approved", "auto", "denied", "blocked", "cancelled", "timeout", "unknown")):
            self.log.record("codex", "otel", event, "s", str(i), at=BEGIN)
        totals, _ = report.summarize(self.rows(), END)
        self.assertEqual(report.auto_rate(totals), "1/4 (25.0%)")
        self.assertIn("human approval 1/2 (50.0%)", report.render(self.rows(), END))

    def test_codex_hook_cli_passes_through_and_filters_command(self):
        data = dict(hook_event_name="PreToolUse", session_id="<secret-session>",
                    tool_use_id="secret-call", tool_input={"command": "git push secret"})
        p = self.cli("apk_observe.py", "hook", data=json.dumps(data))
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        self.assertEqual(self.rows()[0]["category"], "git_push")
        self.assertNotIn("secret", self.log.path.read_text(encoding="utf-8"))

    def test_hook_cannot_claim_a_user_decision_and_otlp_cannot_claim_a_hook(self):
        fake = dict(self.codex, decision="approved", source="User", hook_event_name="PermissionRequest")
        proc = self.cli("apk_observe.py", "hook", data=json.dumps(fake))
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))
        self.assertFalse(self.log.path.exists())
        obs.otlp(self.log, packet({"hook_event_name": "PreToolUse", "tool_use_id": "a", "session_id": "<thread>"}))
        self.assertFalse(self.log.path.exists())

    def test_request_and_auto_review_are_not_human_prompts(self):
        for call in ("one", "two"):
            self.log.record("codex", "hook", "request", "s", call, command="git push", at=BEGIN)
            self.log.record("codex", "reviewer", "auto", "s", call, at=BEGIN + 1)
        t, _ = report.summarize(self.rows(), END)
        self.assertEqual((t["requests"], t["prompts"], t["repeat"], t["approved"]), (2, 0, 0, 0))

    def test_unlinked_request_keeps_its_kind_and_never_guesses_an_operation(self):
        obs.codex(self.log, dict(hook_event_name="PermissionRequest", session_id="<thread>",
                                tool_input={"command": "git push secret"}), BEGIN)
        self.assertEqual(self.rows()[0]["event"], "request_gap")
        t, _ = report.summarize(self.rows(), END)
        self.assertEqual((t["unlinked"], t["unlinked_requests"], t["operations"], t["approved"]), (1, 1, 0, 0))

    def test_no_append_through_a_linked_folder(self):
        root = Path(self.env["HOME"])
        (root / "other").mkdir()
        symlink(self.folder, root / "other", target_is_directory=True)
        proc = self.cli("apk_observe.py", "hook", data=json.dumps(
            dict(hook_event_name="PermissionRequest", session_id="<thread>", tool_use_id="id")))
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))
        self.assertFalse((root / "other" / obs.FILE).exists())

    def test_no_append_through_final_symlink_or_public_journal(self):
        self.folder.mkdir()
        target = self.folder / "unrelated"
        target.write_text("unchanged", encoding="utf-8", newline="\n")
        symlink(self.log.path, target)
        with self.assertRaises(OSError):
            self.log.record("codex", "user", "approved", "s", "c")
        self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")
        self.log.path.unlink()
        if os.name == "posix":
            self.log.path.touch()
            self.log.path.chmod(0o644)
            with self.assertRaises(ValueError):
                self.log.record("codex", "user", "approved", "s", "c")
            self.assertEqual(self.log.path.read_bytes(), b"")

    def test_receiver_accepts_otlp_and_rejects_invalid_json_without_logging(self):
        body = json.dumps(packet(dict(self.codex, decision="approved", source="Config"))).encode()
        for payload, code in ((body, 200), (b"secret", 400)):
            client, server = socket.socketpair()
            with client, server:
                client.settimeout(5)
                client.sendall(b"POST /v1/logs HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: "
                               + str(len(payload)).encode() + b"\r\n\r\n" + payload)
                obs.Receiver(server, ("127.0.0.1", 0), SimpleNamespace(journal=self.log))
                server.shutdown(socket.SHUT_WR)
                with client.makefile("rb") as response:
                    raw = response.read()
                self.assertIn(str(code).encode(), raw.splitlines()[0])
                self.assertNotIn(b"secret", raw)
        self.assertEqual([r["event"] for r in self.rows()], ["auto"])


if __name__ == "__main__":
    unittest.main()
