"""Offline Hermes contract tests. No platform, real profiles or hook registration."""

import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

if __package__:
    from .cli_runner import isolated_env, symlink
else:
    from cli_runner import isolated_env, symlink

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import generate_hermes as gen  # noqa: E402
import hermes_gate as gate  # noqa: E402
import install_hermes as installer  # noqa: E402

PRIVATE = "sample_" + uuid4().hex
POLICY = """mode = "normal"
workspaces = ["."]
[always_deny]
command_prefixes = [["git", "push", "blocked"], ["git", "reset", "--hard"]]
tools = ["mcp__mail__discard", "bank/*"]
[always_allow]
command_prefixes = [["git", "push", "blocked"], ["git", "push", "safe"]]
tools = ["mail/discard", "mcp_mail_read", "mcp__bank__read", "search/*"]
[dangerous_categories.git_push]
[dangerous_categories.delete_non_temp]
[dangerous_categories.external_message.matchers]
tools = ["mcp__mail__*", "mail/*", "docs/send_note", "search/query"]
[dangerous_categories.deploy.matchers]
command_prefixes = [["deploy", "prod"]]
"""

# Exit immediately on even attempted side effects. The fake input and output use pipes.
AUDIT = """
import os, runpy, sys
sys.argv = sys.argv[1:]
def audit(event, args):
    if event.startswith(("subprocess.", "socket.", "os.spawn", "os.exec", "os.posix_spawn",
                         "os.fork", "os.system", "os.startfile")):
        os._exit(81)
    if event in ("os.remove", "os.mkdir", "os.rmdir", "os.rename", "os.link", "os.symlink", "os.chmod"):
        os._exit(82)
    if event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
        os._exit(83)
sys.addaudithook(audit)
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class HermesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.repo = self.root / "home", self.root / "repo with spaces"
        self.home.mkdir(mode=0o700)
        self.repo.mkdir(mode=0o700)
        self.env = isolated_env({"HOME": str(self.home), "USERPROFILE": str(self.home), "TMPDIR": str(self.root),
                    "PATH": os.environ.get("PATH", ""), "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1"})
        self.config = self.repo / "agent-permission.toml"
        self.config.write_text(POLICY, encoding="utf-8", newline="\n")
        self.target = self.repo / gate.POLICY_REL
        self.user = self.home / gate.POLICY_REL
        self.folder = self.target.parent

    def run_cli(self, name, *args, body="", audit=False, ok=True, private=False):
        cmd = [sys.executable, "-B"]
        if audit:
            cmd.extend(["-c", AUDIT])
        r = subprocess.run([*cmd, TOOLS / (name + ".py"), *args], input=body, cwd=self.repo,
                           env=self.env, capture_output=True, text=True, timeout=20, encoding="utf-8")
        self.assertNotIn(PRIVATE, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        if private:
            self.assertNotIn(str(self.root), r.stdout + r.stderr)
        self.assertEqual(r.returncode == 0, ok, r.stderr)
        if ok:
            self.assertEqual(r.stderr, "")
        return r.stdout

    def build(self, auto=False):
        with patch.dict(os.environ, self.env, clear=True):
            return gen.build(self.config, autonomy=auto, destination=self.target, cwd=self.repo)

    def snapshot(self, auto=False):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.target.write_text(self.build(auto).snippet, encoding="utf-8", newline="\n")

    def hook(self, tool="terminal", raw=None, **data):
        body = json.dumps({"hook_event_name": "pre_tool_call", "tool_name": tool, "tool_input": data,
                           **dict.fromkeys(("session_id", "profile"), PRIVATE), "cwd": str(self.repo),
                           "extra": {"sample": PRIVATE}}) if raw is None else raw
        out = self.run_cli("hermes_gate", "--policy", self.target, body=body, audit=True, private=True)
        obj = json.loads(out)
        if obj:
            self.assertIn(obj["action"], ("approve", "block"))
            self.assertTrue(obj["message"])
            keys = {"message", "action"}
            if obj["action"] == "approve":
                keys.add("rule_key")
                self.assertRegex(obj["rule_key"], r"^apk-[0-9a-f]{24}$")
            self.assertEqual(set(obj), keys)
        return obj

    def test_generated_blocks_yaml_quoting_normalization_and_gaps(self):
        self.config.write_text(POLICY + f'\ntools = ["bad/{PRIVATE}/shape", "mcp__bad", "mcp_x_*oops"]\n'
                               f'paths = ["{PRIVATE}"]\n', encoding="utf-8", newline="\n")
        result = self.build()
        obj = gate.parse_policy(result.snippet.encode())
        self.assertEqual(obj["ask"]["tools"], ["mcp_mail_*", "mcp_docs_send_note", "mcp_search_query"])
        self.assertEqual(obj["protected_paths"], [])
        self.assertEqual(result.report.count("not translated:"), 4)
        self.assertNotIn(PRIVATE, gen.render(result, True))
        self.assertIn('    - "git reset --hard *"', result.yaml)
        self.assertIn('    - "git reset --hard"', result.yaml)
        for key in ("cron_mode", "single_query_mode", "unattended_mode"):
            self.assertIn(f"  {key}: deny\n", result.yaml)
        self.assertIn("approvals:\n  mode: manual", result.yaml)
        self.assertEqual(result.yaml.count("    - command:"), 1)
        self.assertIn("hooks:\n  pre_tool_call:\n    - command:", result.yaml)
        self.assertTrue(result.yaml.endswith("      timeout: 15\n      fail_closed: true\n"))
        command = json.loads(result.yaml.split("    - command: ")[1].splitlines()[0])
        self.assertEqual(shlex.split(command), ["python" if os.name == "nt" else "python3", "-B",
                                                gen.GATE.as_posix(), "--policy", self.target.as_posix()])
        out = self.run_cli("generate_hermes", "--verbose", audit=True)
        for term in ("POLICY JSON", "CONFIG.YAML SNIPPET", "COVERAGE REPORT", "--yolo", "terminal confirmation",
                     "strict double confirmation", "temporary files", "advisory:"):
            self.assertIn(term, out)
        self.assertFalse(self.folder.exists())

    def test_command_precedence_and_stable_key(self):
        self.snapshot()
        for command in ("git push blocked", "git reset --hard"):
            self.assertEqual(self.hook(command=command + " " + PRIVATE)["action"], "block")
        for cmd in ("git status", "git push safe", "git pushy", "echo 'a b'"):
            self.assertEqual(self.hook(command=cmd), {})
        first = self.hook(command="git 'push' " + PRIVATE)
        self.assertEqual(first["action"], "approve")
        self.assertEqual(first, self.hook(command="git   push another"))
        for cmd in ("rm /tmp/example", "rmdir", "unlink", "git clean", "git rm", "deploy prod"):
            reply = self.hook(command=cmd)
            self.assertEqual(reply["action"], "approve")
            self.assertNotEqual(reply["rule_key"], first["rule_key"])

    def test_unsupported_prefixes_and_private_fields_are_only_reported_by_index(self):
        self.config.write_text(f'mode="normal"\nworkspaces=["."]\n[always_allow]\n'
                               f'command_prefixes=[["demo","--token","{PRIVATE}"],["bad*","{PRIVATE}"]]\n', encoding="utf-8", newline="\n")
        out = self.run_cli("generate_hermes", audit=True)
        self.assertIn("not translated: always_allow.command_prefixes[0]", out)
        self.assertIn("not translated: always_allow.command_prefixes[1]", out)
        self.assertFalse(json.loads(self.build().snippet)["allow"]["command_prefixes"])

    def test_mcp_exact_and_wildcard_precedence(self):
        self.snapshot()
        for tool in ("mcp_mail_discard", "mcp_bank_read", "mcp_bank_send"):
            self.assertEqual(self.hook(tool, body=PRIVATE)["action"], "block")
        for tool in ("mcp_mail_read", "mcp_search_query", "mcp_docs_send_note_extra", "mcp_mailbox_send", "read_file"):
            self.assertEqual(self.hook(tool, body=PRIVATE), {})
        for tool in ("mcp_mail_" + PRIVATE, "mcp_docs_send_note"):
            self.assertEqual(self.hook(tool, body=PRIVATE)["action"], "approve")

    def test_modes_categories_and_explicit_protection_switches(self):
        for mode in ("full", "strict"):
            self.config.write_text(POLICY.replace('"normal"', json.dumps(mode)), encoding="utf-8", newline="\n")
            self.snapshot(True)
            for reply in (self.hook(command="git push"), self.hook("mcp_mail_send")):
                self.assertEqual(reply.get("action"), None if mode == "full" else "approve")
            self.assertEqual(self.hook(command="git push blocked")["action"], "block")
            self.assertEqual(self.hook("mcp_bank_read")["action"], "block")
            self.assertEqual(self.hook("patch", path="AGENTS.md")["action"], "block")
        self.config.write_text('mode="normal"\nworkspaces=["."]\n[autonomy]\nprotect_instruction_files=false\n', encoding="utf-8", newline="\n")
        self.snapshot(True)
        self.assertEqual(self.hook(command="git push"), {})
        self.assertEqual(self.hook("patch", path="AGENTS.md"), {})
        self.assertEqual(self.hook("patch", path=self.config.name)["action"], "block")
        self.config.write_text(POLICY + "\n[autonomy]\nprotect_control_plane=false\n", encoding="utf-8", newline="\n")
        self.assertFalse(json.loads(self.build(True).snippet)["protected_paths"])

    def test_control_plane_paths_and_both_input_fields(self):
        self.snapshot()
        self.assertEqual(self.hook("write_file", path=self.config.name), {})
        self.snapshot(True)
        for path in (self.config.name, str(self.target), gate.POLICY_NAME, str(gen.GATE), "./tools/hermes_gate.py",
                     "child/../AGENTS.md", "HERMES.md", "~/.hermes/config.yaml"):
            self.assertEqual(self.hook("write_file", path=path, content=PRIVATE)["action"], "block")
            self.assertEqual(self.hook("patch", file_path=path, text=PRIVATE)["action"], "block")
        self.assertEqual(self.hook("patch", path="ok", file_path=self.config.name)["action"], "block")
        self.assertEqual(self.hook("patch", path="notes.md", text=PRIVATE), {})
        self.assertEqual(self.hook("patch")["action"], "block")

    def test_routine_and_unparsed_shell_return_to_hermes(self):
        self.snapshot()
        for cmd in ("git status && git diff", "ls | head -n 5", "echo hi > out.txt", "cat < in.txt",
                    "echo a\necho b", "echo $(pwd)", "echo `pwd`", "echo 'ok && rm keep.txt'",
                    "echo '&&' git reset --hard", r"echo \; rm keep.txt", 'echo "|" git push',
                    "git push '" + PRIVATE, 'echo "unfinished'):
            with self.subTest(command=cmd):
                self.assertEqual(self.hook(command=cmd), {})

    def test_command_segments_keep_allow_local_and_deny_global(self):
        self.snapshot()
        self.assertEqual(self.hook(command="git push safe && git status"), {})
        for cmd in ("git status && rm keep.txt", "cd sub && git push origin main", "echo ok;git push",
                    "echo $(rm x)", "echo ok\nrm a", "ls | rm keep.txt", "(git push) & echo ok",
                    "git push safe && rm keep.txt", "rm keep.txt && git push safe", "git push > out.txt"):
            with self.subTest(command=cmd):
                reply = self.hook(command=cmd + " " + PRIVATE)
                self.assertEqual(reply["action"], "approve")
                for value in ("keep.txt", "origin", "main", "git push", "rm "):
                    self.assertNotIn(value, json.dumps(reply))
        for cmd in ("git status && git reset --hard", "rm keep.txt; git reset --hard",
                    "git push safe && git push blocked", "git reset --hard | git push safe"):
            self.assertEqual(self.hook(command=cmd), {"action": "block", "message": gate.BLOCKED})
        mixed = self.hook(command="rm a && git push " + PRIVATE)
        self.assertEqual(mixed["action"], "approve")
        self.assertNotEqual(mixed, self.hook(command="rm a"))
        self.assertNotEqual(mixed, self.hook(command="git push"))
        self.assertEqual(mixed, self.hook(command="git push origin main; rm b"))
        self.config.write_text(POLICY.replace('"normal"', '"full"'), encoding="utf-8", newline="\n")
        self.snapshot()
        self.assertEqual(self.hook(command="git status && rm keep.txt"), {})
        self.assertEqual(self.hook(command="rm keep.txt && git reset --hard")["action"], "block")

    def test_v4a_patch_checks_each_header_and_ignores_body_text(self):
        self.snapshot(True)
        start = "*** Begin Patch\n*** Update File: app.py\n"
        end = "\n*** End Patch"
        body = "@@\n-old\n+" + PRIVATE + "\n+*** Delete File: agent-permission.toml"
        self.assertEqual(self.hook("patch", patch=start + body + end), {})
        for header in ("Update File", "Add File", "Delete File", "Move to"):
            with self.subTest(header=header):
                prefix = start if header == "Move to" else start + body + "\n"
                text = prefix + f"*** {header}: sub/../agent-permission.toml" + end
                self.assertEqual(self.hook("patch", patch=text), {"action": "block", "message": gate.BLOCKED})
        with (patch("os.open", side_effect=AssertionError), patch("builtins.open", side_effect=AssertionError),
              patch("os.readlink", side_effect=AssertionError), patch("os.path.realpath", side_effect=AssertionError)):
            self.assertFalse(gate.protected({"tool_name": "patch", "cwd": str(self.repo)},
                                            {"patch": start + "*** Move to: new name.py" + end},
                                            [str(self.config)]))

    def test_bad_requests_never_echo_or_pass(self):
        self.snapshot()
        for raw in ("[]", "{", "{}", '{"tool_input":NaN}', '{"a":1,"a":2}', PRIVATE * 30000):
            self.assertEqual(self.hook(raw=raw)["action"], "block")
        self.assertEqual(self.hook(raw='{"tool_name":"terminal","tool_input":{"command":"ls"}}')["action"], "block")
        for cmd in (None, 1, "", "echo \x00" + PRIVATE):
            self.assertEqual(self.hook(command=cmd)["action"], "block")

    def test_missing_oversize_corrupt_duplicate_and_invalid_schema(self):
        error = {"action": "block", "message": "Agent Permission Kit policy could not be loaded (fail-closed)."}
        self.assertEqual(self.hook(), error)
        self.snapshot()
        good = self.target.read_text(encoding="utf-8")
        for raw in (PRIVATE, "{}", "[]", " " * (gen.C.MAX_RULES + 1), good.replace('"schema_version": 1', '"schema_version": true'),
                    good.replace('"mode":', '"mode":"full", "mode":'), good.replace('"git"', 'null'),
                    good.replace('"mcp_mail_*"', '"*"'), good.replace('"protected_paths": []', '"protected_paths": [42]')):
            self.target.write_text(raw, encoding="utf-8", newline="\n")
            self.assertEqual(self.hook(command=PRIVATE), error)

    def test_installer_and_hook_refuse_links_including_parents(self):
        source = self.root / PRIVATE
        source.write_text(self.build().snippet, encoding="utf-8", newline="\n")
        self.folder.mkdir(parents=True)
        for make in (self.target.hardlink_to, lambda src: symlink(self.target, src)):
            make(source)
            self.assertEqual(self.hook()["message"], gate.LOAD_ERROR)
            self.run_cli("install_hermes", "--target-dir", self.folder, "--apply", ok=False)
            self.target.unlink()
        self.folder.rmdir()
        symlink(self.folder, self.root, target_is_directory=True)
        (self.root / gate.POLICY_NAME).write_text(self.build().snippet, encoding="utf-8", newline="\n")
        self.assertEqual(self.hook()["message"], gate.LOAD_ERROR)
        self.run_cli("install_hermes", "--target-dir", self.folder, "--apply", ok=False)
        self.assertEqual(source.read_text(encoding="utf-8"), self.build().snippet)

    def test_apply_backup_permissions_noop_and_manual_config_preserved(self):
        config = self.home / ".hermes/config.yaml"
        config.parent.mkdir()
        config.write_text(PRIVATE, encoding="utf-8", newline="\n")
        flags = ("--scope", "user", "--autonomy")
        preview = self.run_cli("install_hermes", *flags, audit=True)
        self.assertFalse(self.user.exists())
        self.assertIn("PREVIEW", preview)
        first = self.run_cli("install_hermes", *flags, "--apply")
        self.assertIn("verified:", first)
        raw = self.user.read_bytes()
        self.assertIn(raw.decode(), preview)
        self.assertEqual(self.run_cli("install_hermes", *flags, "--apply").count("no-op"), 1)
        self.assertEqual(list(self.user.parent.iterdir()), [self.user])
        self.user.write_bytes(b"\xff" + PRIVATE.encode())
        if os.name == "posix":
            self.user.chmod(0o644)
        self.run_cli("install_hermes", *flags, "--apply")
        backup, = self.user.parent.glob(gate.POLICY_NAME + ".*.bak")
        self.assertEqual(backup.read_bytes(), b"\xff" + PRIVATE.encode())
        self.assertEqual(raw, self.user.read_bytes())
        if os.name == "posix":
            for path in (backup, self.user):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.user.chmod(0o644)
            self.run_cli("install_hermes", *flags, "--apply")
            self.assertEqual(stat.S_IMODE(self.user.stat().st_mode), 0o600)
        self.assertEqual(config.read_text(encoding="utf-8"), PRIVATE)

    def test_readback_failures_and_unsafe_targets(self):
        result = self.build()
        with patch.object(installer, "readback", return_value=b"wrong"):
            with self.assertRaisesRegex(gen.C.Failure, "verification FAILED"):
                installer.execute(result, str(self.folder), True)
            with self.assertRaisesRegex(gen.C.Failure, "verification FAILED"):
                installer.execute(result, str(self.folder), True)
            self.target.write_bytes(b"previous")
            with self.assertRaisesRegex(gen.C.Failure, "backup verification failed"):
                installer.execute(result, str(self.folder), True)
            self.assertEqual(self.target.read_bytes(), b"previous")
        for name in ("config.yaml", ".env", "profile.md", "shell-hooks-allowlist.json"):
            self.run_cli("install_hermes", "--target-dir", name, "--apply", ok=False)
            self.assertFalse((self.repo / name).exists())

    def test_project_sync_inventory_and_drift_under_audit(self):
        subprocess.run(["git", "init", "-q"], cwd=self.repo, env=self.env, check=True)
        self.run_cli("sync", "--target", "hermes", "--apply", "--autonomy")
        self.assertTrue(self.target.is_file())
        self.assertFalse(self.user.exists())
        report = json.loads(self.run_cli("inspect_local", "--json", audit=True, private=True))
        hermes = report["platforms"]["hermes"]
        self.assertEqual(hermes["status"], "found")
        self.assertEqual(hermes["files"][-1]["mode"], "normal")
        self.assertNotIn("command_prefixes", json.dumps(report))

        def drift(*extra):
            out = self.run_cli("doctor", "--config", self.config, "--json", "--autonomy", *extra,
                               audit=True, private=True)
            self.assertNotIn("protected_paths", out)
            return {t["scope"]: t["status"] for t in json.loads(out)["drift"]["targets"] if t["platform"] == "hermes"}

        self.assertEqual(drift(), {"project": "in_sync", "user": "not_installed"})
        self.run_cli("sync", "--target", "hermes", "--scope", "user", "--autonomy", "--apply")
        self.assertEqual(drift(), {"project": "in_sync", "user": "in_sync"})
        self.assertEqual(drift("--target-dir", self.folder), {"custom": "in_sync"})
        obj = json.loads(self.target.read_bytes())
        obj["mode"] = "strict"
        self.target.write_text(json.dumps(obj), encoding="utf-8", newline="\n")
        self.assertEqual(drift()["project"], "drifted")
        self.target.write_text(PRIVATE, encoding="utf-8", newline="\n")
        self.assertEqual(drift()["project"], "unreadable")
        self.assertIn("运行时未实测", self.run_cli("doctor", "--lang", "zh", audit=True, private=True))


if __name__ == "__main__":
    unittest.main()
