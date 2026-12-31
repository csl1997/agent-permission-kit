"""Project wizard behavior. No live configuration, prompts, sessions or external services."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
from cli_runner import isolated_env, run_cli, symlink
import setup_codex as W  # noqa: E402
import codex_setup_core as core  # noqa: E402
import codex_rule_check as check  # noqa: E402
import codex_preferences as prefs  # noqa: E402
from generate_codex_test import rules_in, tree  # noqa: E402


class SetupTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.work = self.base / "sample project"
        self.work.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.env = isolated_env(dict(PATH=os.environ.get("PATH", ""), HOME=str(self.home), TMPDIR=str(self.base),
                        CODEX_HOME=str(self.home / "scratch-codex"),
                        GIT_CEILING_DIRECTORIES=str(self.base), GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1"))
        subprocess.run(["git", "init", "-q"], cwd=self.work, env=self.env, check=True)
        self.config, self.rules = core.targets(self.work)
        self.sentinels = [self.work / "AGENTS.md", self.work / ".codex/config.toml",
                          self.work / ".codex/rules/other.rules", self.home / ".codex/config.toml"]
        for path in self.sentinels:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private-fixture")
        self.before = tree(self.base)

    def cli(self, *args, stdin=""):
        return run_cli(W.__file__, "--project", self.work, *args, cwd=self.base, env=self.env,
                       stdin=stdin, text=True, timeout=40, real=getattr(self, "real_cli", False))

    def terminal(self, *args, answers=(), apply=True):
        out = io.StringIO()
        with (mock.patch.dict(os.environ, self.env, clear=True),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out),
              mock.patch.object(sys.stdin, "isatty", return_value=True),
              mock.patch.object(out, "isatty", return_value=True),
              mock.patch.object(W, "clear_pending_input"),
              mock.patch("builtins.input", side_effect=answers)):
            rc = W.main(["--project", str(self.work), *(["--apply"] if apply else []), *args])
        return rc, out.getvalue()

    def install_pilot(self):
        rc, output = self.terminal("--pilot", answers=["SAVE", "INSTALL"])
        self.assertEqual(0, rc, output)
        self.assertEqual(core.G.build(self.config).rules.encode(), self.rules.read_bytes())
        return output

    def test_default_preview_full_diff_zero_writes(self):
        self.real_cli = True
        result = self.cli("--defaults", "--lang", "zh")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(2, result.stdout.count("--- /dev/null"))
        self.assertIn('+workspaces = ["."]', result.stdout)
        self.assertEqual(6, result.stdout.count('+prefix_rule('))
        self.assertNotIn("private-fixture", result.stdout + result.stderr)
        self.assertNotIn("network.enabled", result.stdout)
        self.assertNotIn("default_permissions", result.stdout)
        self.assertIn("仅预览", result.stdout)
        self.assertEqual(self.before, tree(self.base))

    def test_quoted_home_project_and_missing_directory(self):
        project = self.home / "home repo"
        project.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=project, env=self.env, check=True)
        before = tree(self.base)
        result = self.cli("--project", "~/home repo", "--defaults")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(str(project), result.stdout)
        for lang, hint in (("zh", "项目目录不存在"), ("en", "Project directory not found")):
            result = self.cli("--project", "~/missing", "--lang", lang, "--review")
            self.assertNotEqual(0, result.returncode)
            self.assertIn(hint, result.stderr)
            self.assertNotIn("FileNotFoundError", result.stderr)
        self.assertEqual(before, tree(self.base))

    def test_noninteractive_apply_is_refused(self):
        self.real_cli = True
        result = self.cli("--pilot", "--apply", stdin="SAVE\nINSTALL\n")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("terminal", result.stderr)
        self.assertEqual(self.before, tree(self.base))

    def test_chat_preview_never_consumes_approval_or_implicit_targets(self):
        draft = '{"ask":["git_push"]}'
        for flags, data in (
            ([], draft), (["--scope", "project", "--apply"], draft),
            (["--scope", "user", "--verify"], draft), (["--scope", "project"], draft + "\nSAVE\nINSTALL"),
            (["--scope", "user"], '{"ask":["git_push"],"approved":true}'),
            (["--scope", "user"], '{"deny":["git_push"],"ask":["git_push"]}'),
            (["--scope", "project"], '{"ask":["git_commit"],"ask":["git_push"]}'),
            (["--scope", "project"], 'private-fixture'),
            (["--scope", "project"], '{"scope":"user","ask":["git_push"]}'),
        ):
            with self.subTest(flags=flags, data=data):
                proc = self.cli("--draft-stdin", *flags, stdin=data)
                self.assertNotEqual(0, proc.returncode)
                self.assertNotIn("private-fixture", proc.stdout + proc.stderr)
        for kind in ("project", "user"):
            proc = subprocess.run([sys.executable, "-B", W.__file__, "--draft-stdin", "--scope", kind],
                                  input=draft, env=self.env, cwd=self.work, capture_output=True, text=True, encoding="utf-8")
            if kind == "project":
                self.assertNotEqual(0, proc.returncode)
            else:
                self.assertEqual(0, proc.returncode, proc.stderr)
                self.assertNotIn(str(self.work), proc.stdout)
                self.assertIn(str(self.user_paths()[0]), proc.stdout)
        self.assertEqual(self.before, tree(self.base))

    def test_chat_preview_and_separate_file_approvals_use_exact_paths(self):
        # Simulate each independent owner decision only in the disposable fixture.
        line = '{"ask":["git_push"],"deny":["prefix:npm publish"]}\n'
        for kind, config, rules in (("user", *self.user_paths()), ("project", self.config, self.rules)):
            with self.subTest(scope=kind):
                args = ("--draft-stdin", "--scope", kind)
                before = tree(self.base)
                first = self.cli(*args, stdin=line)
                self.assertEqual(0, first.returncode, first.stderr)
                self.assertEqual(2, first.stdout.count("--- /dev/null"))
                self.assertIn('+mode = "unrestricted"', first.stdout)
                self.assertIn(str(config), first.stdout)
                self.assertIn(str(rules), first.stdout)
                self.assertEqual(first.stdout, self.cli(*args, stdin=line).stdout)
                self.assertEqual(before, tree(self.base))

                with mock.patch.dict(os.environ, self.env, clear=True):
                    review = first.stdout.split("Review ID (never approval) ")[1].splitlines()[0]
                    plan = prefs.recheck_chat(line.encode(), review, kind=kind, project=self.work)
                    core.create_approved(plan, 0)
                self.assertFalse(rules.exists())
                second = self.cli(*args, stdin=line)
                self.assertEqual(1, second.stdout.count("--- /dev/null"))
                self.assertNotIn(plan.review_id, second.stdout)
                self.assertIn(plan.files[1].diff.strip(), second.stdout)
                self.assertFalse(rules.exists())
                with mock.patch.dict(os.environ, self.env, clear=True):
                    with self.assertRaises(prefs.DraftError):
                        prefs.recheck_chat(line.encode(), review, kind=kind, project=self.work)
                    review = second.stdout.split("Review ID (never approval) ")[1].splitlines()[0]
                    fresh = prefs.recheck_chat(line.encode(), review, kind=kind, project=self.work)
                    core.create_approved(fresh, 1)
                    core.verify(fresh.scope, fresh)
                if os.name == "posix":
                    for path in config, rules:
                        self.assertEqual(0o600, stat.S_IMODE(path.stat().st_mode))
                self.assertEqual(plan.files[1].new, rules.read_bytes())
                self.assertEqual(0, self.cli("--scope", kind, "--check").returncode)
                self.assertFalse((self.home / ".codex" / "rules" / self.rules.name).exists())
                if kind == "user":
                    self.assertFalse(self.config.exists() or self.rules.exists())

    def test_chat_user_only_never_hides_a_collision_with_the_checkout(self):
        with (mock.patch.dict(os.environ, self.env, clear=True), contextlib.chdir(self.work)):
            for home in self.work, self.work / ".codex":
                os.environ["CODEX_HOME"] = str(home)
                with self.assertRaises(core.C.Failure):
                    core.resolve_scope("user", user_only=True)
        self.assertEqual(self.before, tree(self.base))

    def test_first_install_does_not_replace_a_last_instant_creation(self):
        real_link = os.link

        def concurrent_creator(source, target):
            Path(target).write_bytes(b"owner")
            real_link(source, target)

        with (mock.patch.object(check.shutil, "which", return_value=None),
              mock.patch.object(os, "link", side_effect=concurrent_creator)):
            rc, _ = self.terminal("--defaults", answers=["SAVE"])
        self.assertNotEqual(0, rc)
        self.assertEqual(b"owner", self.config.read_bytes())
        self.assertFalse(self.rules.exists())

    def test_chat_preview_fingerprint_tracks_optional_layers_and_scope(self):
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check.shutil, "which", return_value=None)):
            scope = core.resolve_scope("project", self.work)
            original = core.preview(scope, core.DEFAULTS, {})
            self.assertNotEqual(original.review_id, core.preview(scope, core.PILOT, {}).review_id)
            self.assertNotEqual(original.review_id, core.preview(core.resolve_scope("user", self.work),
                                                                 core.DEFAULTS, {}).review_id)
            self.sentinels[2].write_bytes(b"changed")
            self.assertNotEqual(original.review_id, core.preview(scope, core.DEFAULTS, {}).review_id)
            with self.assertRaises(core.C.Failure):
                core.create_approved(original, 0)
        self.assertFalse(self.config.exists())

    def test_cancellation_eof_and_interrupt(self):
        for answers in ([""], ["yes"], [EOFError], [KeyboardInterrupt]):
            with self.subTest(answers=answers):
                self.assertNotEqual(0, self.terminal("--pilot", answers=answers)[0])
                self.assertEqual(self.before, tree(self.base))
        self.assertNotEqual(0, self.cli(stdin="\n").returncode)
        self.assertEqual(self.before, tree(self.base))

    def test_retry_requires_the_exact_word_for_each_file(self):
        words = iter(("save", " SAVE ", "SAVE", "install", "Install", "INSTALL"))
        seen = []

        def answer(_):
            seen.append((self.config.exists(), self.rules.exists()))
            return next(words)

        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal("--defaults", "--lang", "zh", answers=answer)
        self.assertEqual(0, rc, out)
        self.assertEqual([(False, False)] * 3 + [(True, False)] * 3, seen)
        self.assertEqual(2, out.count("--- /dev/null"))
        self.assertTrue(self.rules.exists())

    def test_retry_can_cancel_before_or_after_policy_creation(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal("--defaults", "--lang", "zh", answers=["save", ""])
            self.assertNotEqual(0, rc)
            self.assertEqual(self.before, tree(self.base))
            self.assertIn("未写入任何文件", out)
            rc, out = self.terminal("--defaults", "--lang", "zh", answers=["SAVE", "install", ""])
            self.assertNotEqual(0, rc)
            self.assertTrue(self.config.exists())
            self.assertFalse(self.rules.exists())
            self.assertIn("已保存的文件会保留", out)

    def test_retry_still_rechecks_layers(self):
        words = iter(("save", "SAVE"))

        def answer(_):
            word = next(words)
            if word == "SAVE":
                self.sentinels[2].write_bytes(b"edited")
            return word

        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal("--defaults", answers=answer)
        self.assertNotEqual(0, rc)
        self.assertIn("layers changed", out)
        self.assertFalse(self.config.exists() or self.rules.exists())

    def test_pilot_only_creates_two_files_and_check_detects_drift(self):
        self.assertNotEqual(0, self.cli("--check").returncode)
        self.assertIn("Disk verified", self.install_pilot())
        allowed = {p.relative_to(self.base).as_posix() for p in (self.config, self.rules)}
        after = tree(self.base)
        self.assertEqual(allowed, set(after) - set(self.before))
        self.assertEqual(self.before, {p: after[p] for p in self.before})
        if os.name != "nt":
            for p in (self.config, self.rules):
                self.assertEqual(0o600, stat.S_IMODE(p.stat().st_mode))
        policy = tomllib.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual({"mode": "unrestricted"}, policy["network"])
        with mock.patch.dict(os.environ, self.env, clear=True):
            data = tomllib.loads(core.G.build(self.config, autonomy=True).snippet)
        self.assertEqual({"enabled": True}, data["permissions"][core.G.PROFILE]["network"])
        self.assertNotIn("features", data)
        self.assertFalse(policy["learning"]["enabled"])
        self.assertEqual(["codex"], policy["sync_targets"])
        self.assertNotIn("always_allow", policy)
        rules = rules_in(self.rules.read_text(encoding="utf-8"))
        self.assertEqual(14, len(rules))
        self.assertEqual({"prompt"}, set(rules.values()))
        self.assertIn(("python3", "-m", "pip", "install"), rules)
        self.assertIn(("echo", "APK_ASK"), rules)
        self.assertNotIn(("echo", "APK_CONTROL"), rules)
        self.assertEqual(0, self.cli("--check").returncode)
        self.assertEqual(0, self.terminal("--pilot")[0])
        self.assertEqual(after, tree(self.base))
        self.rules.write_bytes(b"different")
        self.assertNotEqual(0, self.cli("--check").returncode)
        self.assertEqual(b"different", self.rules.read_bytes())

    def test_resume_after_declining_rules(self):
        rc, out = self.terminal("--defaults", "--lang", "zh", answers=[""])
        self.assertNotEqual(0, rc)
        self.assertEqual(self.before, tree(self.base))
        self.assertEqual("已停止，未写入任何文件。", out.splitlines()[-1])

        rc, out = self.terminal("--defaults", "--lang", "zh", answers=["SAVE", ""])
        self.assertNotEqual(0, rc)
        self.assertTrue(self.config.exists())
        self.assertFalse(self.rules.exists())
        self.assertEqual("已停止，已保存的文件会保留。", out.splitlines()[-1])
        self.assertNotEqual(0, self.cli("--check").returncode)

        saved = tree(self.base)
        rc, out = self.terminal("--defaults", "--lang", "zh", answers=[""])
        self.assertNotEqual(0, rc)
        self.assertEqual(saved, tree(self.base))
        self.assertEqual("已停止，未写入任何文件。", out.splitlines()[-1])
        self.assertEqual(0, self.terminal("--defaults", answers=["INSTALL"])[0])
        self.assertEqual(0, self.cli("--check").returncode)

    def test_conflicting_config_or_rule_is_not_printed_or_replaced(self):
        for path in (self.config, self.rules):
            with self.subTest(path=path):
                path.write_bytes(b"private-fixture")
                old = tree(self.base)
                rc, out = self.terminal("--defaults")
                self.assertNotEqual(0, rc)
                self.assertNotIn("private-fixture", out)
                self.assertEqual(old, tree(self.base))
                path.unlink()

    def test_changed_target_during_approval(self):
        def edited(_):
            self.rules.write_bytes(b"concurrent edit")
            return "SAVE"

        self.assertNotEqual(0, self.terminal("--defaults", answers=edited)[0])
        self.assertFalse(self.config.exists())
        self.assertEqual(b"concurrent edit", self.rules.read_bytes())

    def test_changed_policy_after_save(self):
        def edited(_):
            if not self.config.exists():
                return "SAVE"
            self.config.write_bytes(b"concurrent edit")
            return "INSTALL"

        self.assertNotEqual(0, self.terminal("--pilot", answers=edited)[0])
        self.assertFalse(self.rules.exists())
        self.assertEqual(b"concurrent edit", self.config.read_bytes())

    def test_readback_failure_never_claims_success(self):
        with mock.patch.object(core.I, "install", return_value=(None, 0)):
            rc, out = self.terminal("--defaults", answers=["SAVE"])
        self.assertNotEqual(0, rc)
        self.assertIn("Readback failed", out)
        self.assertNotIn("Disk verified", out)
        self.assertEqual(self.before, tree(self.base))

    def test_symlinks_and_hardlinks(self):
        with self.subTest(kind="symlink"):
            symlink(self.rules, self.sentinels[0])
            self.assertNotEqual(0, self.cli("--defaults").returncode)
            self.rules.unlink()
        os.link(self.sentinels[0], self.config)
        self.assertNotEqual(0, self.cli("--pilot").returncode)
        self.assertEqual(b"private-fixture", self.sentinels[0].read_bytes())

    def test_custom_interaction_and_menu_validation(self):
        # Inherit deletion, deny push and messages, ask for payments. Also exercise invalid input.
        answers = ["0", "3", "2", "2", "1", "", "", "", "bad;command", "git", "fakecli upload",
                   "2", "fakecli upload more", "fakecli deploy", "3", "1", "", "SAVE", "INSTALL"]
        rc, out = self.terminal(answers=["1", "3", *answers])
        self.assertEqual(0, rc, out)
        rules = rules_in(self.rules.read_text(encoding="utf-8"))
        self.assertEqual({("git", "push"): "forbidden", ("fakecli", "upload"): "forbidden",
                          ("fakecli", "deploy"): "prompt"}, rules)
        data = tomllib.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn("external_message", data["always_deny"]["categories"])
        self.assertNotIn("delete_non_temp", data["dangerous_categories"])
        self.assertIn("payment", data["dangerous_categories"])
        self.assertEqual(core.G.build(self.config).rules.encode(), self.rules.read_bytes())

    def test_git_root_from_subdirectory_and_no_fallback_outside_git(self):
        sub = self.work / "sub"
        sub.mkdir()
        result = self.cli("--project", str(sub), "--defaults")
        self.assertIn(str(self.config), result.stdout)
        self.assertNotIn(str(sub / self.config.name), result.stdout)
        # Git stops before crossing the ceiling, so start one level below it.
        self.assertNotEqual(0, self.cli("--project", str(self.home), "--defaults").returncode)

    def test_git_environment_cannot_redirect_the_project(self):
        self.env.update(GIT_DIR=str(self.work / ".git"), GIT_WORK_TREE=str(self.home))
        rc, _ = self.terminal("--defaults", answers=["SAVE", "INSTALL"])
        self.assertNotEqual(0, rc)
        self.assertEqual(self.before, tree(self.base))

    def test_final_check_also_catches_non_native_changes(self):
        install = core.I.install

        def drift(*args, **kwargs):
            result = install(*args, **kwargs)
            if self.rules.exists():
                self.config.write_bytes(self.config.read_bytes().replace(b"false", b"true"))
            return result

        with mock.patch.object(core.I, "install", side_effect=drift):
            rc, out = self.terminal("--pilot", answers=["SAVE", "INSTALL"])
        self.assertNotEqual(0, rc)
        self.assertNotIn("Disk verified", out)

    def test_custom_prefix_cannot_break_control(self):
        result = self.cli(stdin="1\n1\n3\n" + "\n" * 6 + "1\necho APK_CONTROL\n\n")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Overlaps", result.stdout)
        self.assertNotIn('["echo", "APK_CONTROL"]', result.stdout)

    def user_paths(self):
        home = Path(self.env["CODEX_HOME"])
        return home / self.config.name, home / "rules" / self.rules.name

    def test_interactive_all_projects_separate_paths_and_approvals(self):
        config, rules = self.user_paths()
        project_before = tree(self.work)
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["2", "1", "SAVE", ""])
            self.assertNotEqual(0, rc)
            self.assertIn(str(config), out)
            self.assertIn(str(rules), out)
            self.assertTrue(config.exists())
            self.assertFalse(rules.exists())
            rc, out = self.terminal("--scope", "user", "--pilot", answers=["INSTALL"])
            self.assertEqual(0, rc, out)
        self.assertEqual(14, len(rules_in(rules.read_text(encoding="utf-8"))))
        self.assertEqual(project_before, tree(self.work))
        self.assertEqual(0, self.cli("--scope", "user", "--check").returncode)
        self.assertNotEqual(0, self.cli("--check").returncode)
        rules.write_bytes(b"private-fixture")
        before = tree(self.base)
        rc, out = self.terminal("--scope", "user", "--pilot")
        self.assertNotEqual(0, rc)
        self.assertNotIn("private-fixture", out)
        self.assertEqual(before, tree(self.base))

    def test_workspace_roots_follow_scope_in_policy_and_autonomy_output(self):
        user_config, user_rules = self.user_paths()
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check.shutil, "which", return_value=None)):
            for kind, path, raw, effective in (
                ("project", self.config, ".", str(self.work)),
                ("user", user_config, "~/project", "~/project"),
            ):
                with self.subTest(scope=kind):
                    rc, out = self.terminal("--scope", kind, "--pilot", answers=["SAVE", "INSTALL"])
                    self.assertEqual(0, rc, out)
                    self.assertEqual([raw], tomllib.loads(path.read_text(encoding="utf-8"))["workspaces"])
                    snippet = core.G.build(path, autonomy=True).snippet
                    profile = tomllib.loads(snippet)["permissions"][core.G.PROFILE]
                    self.assertEqual({effective: True}, profile["workspace_roots"])
        self.assertEqual(self.rules.read_bytes(), user_rules.read_bytes())

    def test_default_home_and_user_only_outside_git(self):
        del self.env["CODEX_HOME"]
        with (mock.patch.dict(os.environ, self.env, clear=True), contextlib.chdir(self.home)):
            scope = core.resolve_scope("user")
            self.assertIsNone(scope.project)
            self.assertEqual(self.home / ".codex" / self.config.name, scope.config)
            self.assertEqual(self.home / ".codex" / "rules" / self.rules.name, scope.rules)
            self.assertEqual((("user", scope.rules.parent),), scope.layers)
            with self.assertRaises(core.C.Failure):
                core.resolve_scope("project")
        self.assertEqual(self.before, tree(self.base))

    def test_ambiguous_user_home_cannot_target_the_project(self):
        for home in ("relative", self.work, self.work / ".codex"):
            with self.subTest(home=home):
                self.env["CODEX_HOME"] = str(home)
                self.assertNotEqual(0, self.terminal("--scope", "user", "--pilot")[0])
                if home != "relative":
                    self.assertNotEqual(0, self.terminal("--scope", "project", "--pilot")[0])
        self.assertEqual(self.before, tree(self.base))

    def test_existing_user_rules_only_still_need_policy_approval(self):
        config, rules = self.user_paths()
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check.shutil, "which", return_value=None)):
            scope = core.resolve_scope("user", self.work)
            initial = core.preview(scope, core.PILOT, {})
            rules.parent.mkdir(parents=True)
            rules.write_bytes(initial.files[1].new)
            plan = core.preview(scope, core.PILOT, {})
            self.assertFalse(plan.complete)
            self.assertEqual(core.Status(core.State.INSTALLED, 14, 14), plan.status)
            self.assertNotEqual(0, self.terminal("--scope", "user", "--pilot", answers=[""])[0])
            self.assertFalse(config.exists())
            rc, out = self.terminal("--scope", "user", "--pilot", answers=["SAVE"])
            self.assertEqual(0, rc, out)
            self.assertEqual(initial.files[0].new, config.read_bytes())
            self.assertEqual(initial.files[1].new, rules.read_bytes())

    def test_back_rebuilds_the_plan_before_either_write(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal("--scope", "user", "--pilot", answers=["BACK", "1", "2", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        self.assertFalse(any(p.exists() for p in self.user_paths()))
        self.assertEqual(6, len(rules_in(self.rules.read_text(encoding="utf-8"))))
        self.assertEqual(4, out.count("--- /dev/null"))

    def test_sentence_to_reviewed_draft_without_launching_agent_or_questionnaire(self):
        line = ("我希望 Codex 尽可能自主工作。删除文件、Git 推送、对外发消息和付款之前问我。"
                "其他正常开发操作不用额外询问，禁止发布 npm 包。")
        answers = ["1", "4", line, "1", "SAVE", "INSTALL"]
        with (mock.patch.object(core.C, "git_toplevel", return_value=str(self.work)),
              mock.patch.object(check.shutil, "which", return_value=None),
              mock.patch.object(W, "questionnaire", side_effect=AssertionError),
              mock.patch.object(subprocess, "run") as run):
            rc, out = self.terminal("--lang", "zh", answers=answers)
        self.assertEqual(0, rc, out)
        run.assert_not_called()
        self.assertLess(out.index("配置草案"), out.index("3/5"))
        self.assertLess(out.index("3/5"), out.index("--- /dev/null"))
        self.assertNotIn(line, out + self.config.read_text(encoding="utf-8") + self.rules.read_text(encoding="utf-8"))
        self.assertEqual(["custom_1"], tomllib.loads(self.config.read_text(encoding="utf-8"))["always_deny"]["categories"])
        self.assertEqual((core.DEFAULTS, {("npm", "publish"): "deny"}), prefs.selections(prefs.parse(line)))
        rules = rules_in(self.rules.read_text(encoding="utf-8"))
        self.assertEqual("forbidden", rules.pop(("npm", "publish")))
        self.assertEqual({p: "prompt" for group in core.C.BUILTIN_PREFIXES.values() for p in group}, rules)

    def test_conflict_only_asks_about_the_ambiguous_choice(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "推送先问，禁止 git push，删除先问",
                                             "", "2", "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        rules = rules_in(self.rules.read_text(encoding="utf-8"))
        self.assertEqual("forbidden", rules[("git", "push")])
        self.assertEqual("prompt", rules[("rm",)])

    def test_natural_edit_and_single_item_change_preserve_other_selections(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "删除先问，禁止 npm publish",
                                             "2", "删除改为禁止，提交先问", "3", "2", "1",
                                             "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        rules = rules_in(self.rules.read_text(encoding="utf-8"))
        for prefix in (("rm",), ("npm", "publish")):
            self.assertEqual("forbidden", rules[prefix])
        for prefix in (("git", "push"), ("git", "commit")):
            self.assertEqual("prompt", rules[prefix])

    def test_agent_draft_cannot_replace_owner_approval(self):
        line = '{"ask":["git_push"],"deny":["prefix:npm publish"],"inherit":["git_commit"]}'
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["2", "4", "?", line, "1", ""])
            self.assertNotEqual(0, rc)
            self.assertEqual(2, out.count("--- /dev/null"))
            self.assertEqual(self.before, tree(self.base))
            rc, out = self.terminal(answers=["2", "4", line, "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        self.assertEqual({("git", "push"): "prompt", ("npm", "publish"): "forbidden"},
                         rules_in(self.user_paths()[1].read_text(encoding="utf-8")))
        self.assertFalse(self.config.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX terminal fixture")
    def test_pasted_lines_cannot_approve_files(self):
        import pty
        import select
        import time

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        cmd = [sys.executable, "-B", W.__file__, "--scope", "project", "--apply"]
        with subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, cwd=self.work, env=self.env) as proc:
            try:
                os.write(master, b'4\n{"ask":["git_push"]}\n1\nSAVE\nINSTALL\n')
                output = bytearray()
                deadline = time.monotonic() + 40
                for prompt, answer in ((b"Type SAVE", b"SAVE\nINSTALL\n"), (b"Type INSTALL", b"\n")):
                    while prompt not in output:
                        remaining = deadline - time.monotonic()
                        self.assertIsNone(proc.poll())
                        self.assertTrue(remaining > 0 and select.select([master], [], [], remaining)[0])
                        output.extend(os.read(master, 4096))
                    self.assertFalse(self.rules.exists())
                    self.assertEqual(prompt == b"Type INSTALL", self.config.exists())
                    os.write(master, answer)
                self.assertEqual(1, proc.wait(timeout=5))
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertTrue(self.config.exists())
        self.assertFalse(self.rules.exists())

    def test_abandoned_edit_and_inherited_custom_prefix(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "推送先问，禁止 npm publish", "2", "",
                                             "2", "npm publish 照旧", "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        final = out.split("Draft · no files written")[-1].split("Review the draft")[0]
        self.assertTrue(any("Inherit" in row and "npm publish" in row for row in final.splitlines()))
        self.assertEqual({("git", "push"): "prompt"}, rules_in(self.rules.read_text(encoding="utf-8")))

    def test_unrecognized_or_skipped_draft_never_silently_applies(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "禁止推送", "2", "付款先问，private-fixture",
                                             "提交先问", "1", ""])
            self.assertNotEqual(0, rc)
            self.assertNotIn("private-fixture", out)
            self.assertNotIn("+[dangerous_categories.payment]", out)
            self.assertIn("+[dangerous_categories.git_push]", out)
            self.assertEqual(self.before, tree(self.base))
            rc, out = self.terminal(answers=["1", "4", "推送先问", "4", "禁止提交", "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        self.assertEqual({("git", "commit"): "forbidden"}, rules_in(self.rules.read_text(encoding="utf-8")))

    def test_draft_return_to_menu_preserves_manual_fallback(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "", "4", "提交先问", "0", "2", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        self.assertEqual(6, len(rules_in(self.rules.read_text(encoding="utf-8"))))

    def test_temp_exception_needs_a_choice_and_never_emits_allow(self):
        text = "我希望删除临时文件时不需要问我，但删除其他文件时需要问我。"
        with mock.patch.object(check.shutil, "which", return_value=None):
            for choice, decision in (("1", "prompt"), ("2", "forbidden"), ("3", None)):
                with self.subTest(choice=choice):
                    rc, out = self.terminal("--lang", "zh", answers=["1", "4", text, choice, "1", ""])
                    self.assertNotEqual(0, rc)
                    self.assertEqual(self.before, tree(self.base))
                    self.assertEqual(2, out.count("--- /dev/null"))
                    self.assertEqual(5 if decision else 0, out.count("+prefix_rule("))
                    if decision:
                        self.assertEqual(5, out.count(f'decision = "{decision}"'))
                    self.assertNotIn('decision = "allow"', out)
            rc, out = self.terminal(answers=["1", "4", text, "", "禁止推送", "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        self.assertEqual({("git", "push"): "forbidden"}, rules_in(self.rules.read_text(encoding="utf-8")))

    def test_explicit_alternative_keeps_other_edits_and_prior_choices(self):
        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal(answers=["1", "4", "提交先问", "2",
                                            "删除临时文件不用问，但删除其他文件先问，禁止推送", "1",
                                            "2", "仅禁止 npm install", "2", "1", "SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        result = rules_in(self.rules.read_text(encoding="utf-8"))
        self.assertEqual("forbidden", result[("git", "push")])
        self.assertEqual("prompt", result[("git", "commit")])
        for key, decision in (("delete_non_temp", "prompt"), ("dependencies", "forbidden")):
            for prefix in core.PREFIXES[key]:
                self.assertEqual(decision, result[prefix])
        self.assertEqual(13, len(result))

    def test_no_partial_alternative_on_unknown_or_conflicting_scope(self):
        line = "Don't ask before deleting temporary files, but ask before deleting other files."
        self.assertEqual(("delete_non_temp", {}), prefs.alternative(line, {}, "scope"))
        reversed_line = "删除其他文件时需要问我，但删除临时文件时不需要问我。"
        with self.assertRaises(prefs.DraftError) as error:
            prefs.parse(reversed_line)
        self.assertEqual(("delete_non_temp", {}), prefs.alternative(reversed_line, {}, error.exception.reason))
        previous = {("npm", "publish", "example"): "deny"}
        self.assertIsNone(prefs.alternative("删除临时文件不用问，禁止发布 npm 包", previous, "scope"))
        for text in ("删除临时文件不用问，除非是昨天的", "只问删除非临时文件，禁止删除",
                     "删除临时文件不用问，禁止 npm install", "删除临时文件不用问，SAVE",
                     "删除临时文件不用问，禁止 git push --force"):
            with self.subTest(text=text):
                self.assertIsNone(prefs.alternative(text, {}, "scope"))

    def test_draft_negation_and_unknowns_never_expand_scope(self):
        expected = {"git_commit": "inherit", "git_push": "ask", ("npm", "publish"): "deny"}
        for line in ("Don't ask before committing, but ask before pushing. Never publish npm packages.",
                     "提交不用问，推送先问，禁止发布 npm 包"):
            self.assertEqual(expected, prefs.parse(line))
        self.assertEqual({"git_commit": None}, prefs.parse("Git commit"))
        self.assertEqual({"git_push": None}, prefs.parse("禁止推送，推送先问，推送先问"))
        with self.assertRaises(prefs.DraftError):
            prefs.selections(prefs.parse("推送"))
        for line in ("只问删除非临时文件", "仅禁止 npm install", "禁止发布", "git push --force",
                     "禁止删除；提交自动放行", "SAVE", "INSTALL", "DELETE EVERYTHING", "禁止推送 | sh",
                     '{"ask":["git_commit"],"ask":["git_push"]}', '{"deny":"git_commit"}',
                     '{"allow":["git_commit"]}', '{"ask":["git_commit"],"apply":true}',
                     '{"scope":"user"}', '{"deny":["prefix:echo APK_CONTROL"]}',
                     '{"ask":["prefix:git"]}', '{"ask":["prefix:fake publish","prefix:fake"]}',
                     '{"ask":["prefix:fake;command"]}', '{"deny":["prefix:fake --token"]}',
                     '{"ask":["prefix:SAVE"]}', '{"deny":["unknown"]}', '{}', "推送先问\nSAVE"):
            with self.subTest(line=line), self.assertRaises(prefs.DraftError):
                prefs.parse(line)

    def test_codex_absent_still_previews_and_installs(self):
        with (mock.patch.object(check.shutil, "which", return_value=None),
              mock.patch.object(check, "decision") as decision):
            rc, out = self.terminal("--pilot", answers=["SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        decision.assert_not_called()
        self.assertLess(out.index("Unknown · codex"), out.index("--- /dev/null"))
        self.assertIn("PATH", out)
        self.assertEqual(2, out.count("--- /dev/null"))
        self.assertEqual(14, len(rules_in(self.rules.read_text(encoding="utf-8"))))
        self.assertIn("Verified 0", out)
        self.assertIn("Unknown 14", out)

    def test_inaccessible_workspace_unknown_without_blocking_installation(self):
        directory = self.base / ".codex" / "rules"
        directory.mkdir(parents=True)
        existing = directory / "example.rules"
        existing.write_bytes(b"private-fixture")
        original = core.C.inspect

        def unreadable(path, *args, **kwargs):
            if Path(path) == existing:
                raise PermissionError
            return original(path, *args, **kwargs)

        with (mock.patch.object(core.C, "inspect", side_effect=unreadable),
              mock.patch.object(check.shutil, "which", return_value="codex"),
              mock.patch.object(check, "decision") as decision):
            rc, out = self.terminal("--workspace", str(self.base), "--defaults", answers=["SAVE", "INSTALL"])
        self.assertEqual(0, rc, out)
        decision.assert_not_called()
        self.assertIn("Unknown · workspace", out)
        self.assertNotIn("private-fixture", out)
        self.assertEqual(2, out.count("--- /dev/null"))
        self.assertEqual(b"private-fixture", existing.read_bytes())
        self.assertEqual(6, len(rules_in(self.rules.read_text(encoding="utf-8"))))

    @unittest.skipUnless(os.name == "posix", "Bash wrapper sample")
    def test_existing_shell_policy_is_visible_even_when_install_changes_nothing_for_it(self):
        if not shutil.which("codex", path=self.env["PATH"]):
            self.skipTest("codex unavailable")
        rules = self.base / ".codex" / "rules"
        rules.mkdir(parents=True)
        (rules / "existing.rules").write_text('prefix_rule(pattern = ["bash"], decision = "prompt")\n', encoding="utf-8", newline="\n")
        (self.work / ".codex/rules/other.rules").write_text('prefix_rule(pattern = ["cat"], decision = "allow")\n', encoding="utf-8", newline="\n")
        before = tree(self.base)
        with mock.patch.dict(os.environ, self.env, clear=True):
            scope = core.resolve_scope("project", self.work, self.base)
            plan = core.preview(scope, core.PILOT, {})
        view, = plan.comparison.views
        by_command = {row.command: row for row in view.rows}
        read = by_command[("cat", "README.md")]
        self.assertEqual(("allow", "allow"), (read.before, read.after))
        write = by_command[check.SHELL_WRITE]
        self.assertEqual(("prompt", "prompt", ("workspace",)), (write.before, write.after, write.restricting))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            W.show_comparison(plan, lambda en, zh: zh)
        self.assertNotIn(check.SHELL_WRITE[-1], output.getvalue())
        self.assertNotIn("private-fixture", output.getvalue())
        self.assertEqual(before, tree(self.base))

    @unittest.skipUnless(os.name == "posix", "Bash wrapper sample")
    def test_document_samples_show_broad_custom_prefix_independently(self):
        if not shutil.which("codex", path=self.env["PATH"]):
            self.skipTest("codex unavailable")
        (self.work / ".codex/rules/other.rules").write_text(
            'prefix_rule(pattern = ["cat"], decision = "forbidden")\n'
            'prefix_rule(pattern = ["bash"], decision = "prompt")\n', encoding="utf-8", newline="\n")
        before = tree(self.base)
        with mock.patch.dict(os.environ, self.env, clear=True):
            scope = core.resolve_scope("project", self.work)
            plan = core.preview(scope, dict.fromkeys(core.CATEGORIES, "inherit"),
                                {("cat",): "ask", ("bash",): "deny"})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            W.show_comparison(plan, lambda en, zh: en)
        samples = [line.split()[-3:] for line in output.getvalue().splitlines() if "README.md" in line]
        self.assertEqual([["forbidden", "forbidden", "prompt"], ["prompt", "forbidden", "forbidden"]], samples)
        self.assertEqual(before, tree(self.base))

    def test_old_cli_cannot_silently_drop_absolute_shell_rule(self):
        def fake(argv, **kwargs):
            if "--resolve-host-executables" in argv:
                raise subprocess.CalledProcessError(2, argv, stderr=b"private-fixture")
            return mock.Mock(stdout=b'{"matchedRules":[]}')

        layers = (("project", self.rules.parent),)
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check.shutil, "which", return_value="codex"),
              mock.patch.object(check.subprocess, "run", side_effect=fake)):
            view = check.compare(layers, self.rules, b"candidate",
                                 [core.CONTROL, check.SHELL_WRITE]).views[0]
        self.assertEqual(check.Row(core.CONTROL, "unmatched", "unmatched"), view.rows[0])
        self.assertEqual(check.Row(check.SHELL_WRITE, "Unknown", "Unknown"), view.rows[1])
        self.assertEqual((("codex", "shell"),), view.errors)
        self.assertNotIn("private-fixture", repr(view))

    def test_comparison_shares_thirty_seconds_with_three_second_call_limit(self):
        layers = (("project", self.rules.parent),)
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check, "time") as clock,
              mock.patch.object(check.shutil, "which", return_value="codex"),
              mock.patch.object(check.subprocess, "run", return_value=mock.Mock(stdout=b'{"matchedRules":[]}')) as run):
            clock.monotonic.side_effect = [0, 13, 28.5, 30]
            view = check.compare(layers, self.rules, b"candidate", [core.PROBE, core.CONTROL]).views[0]
        self.assertEqual([3, 1.5], [call.kwargs["timeout"] for call in run.call_args_list])
        self.assertEqual(check.Row(core.PROBE, "unmatched", "unmatched"), view.rows[0])
        self.assertEqual(check.Row(core.CONTROL, "Unknown", "Unknown"), view.rows[1])
        self.assertEqual((("codex", "timeout"),), view.errors)

    def test_failed_comparison_sanitized_and_never_inferred_as_allow(self):
        layers = (("project", self.rules.parent),)
        for failure, reason in ((ValueError("private-fixture"), "failed"),
                                (subprocess.TimeoutExpired("codex", 3), "timeout"),
                                (OSError("private-fixture"), "failed"),
                                (subprocess.CalledProcessError(1, "codex"), "failed")):
            with (self.subTest(error=reason), mock.patch.dict(os.environ, self.env, clear=True),
                  mock.patch.object(check.shutil, "which", return_value="codex"),
                  mock.patch.object(check.subprocess, "run", side_effect=failure)):
                result = check.compare(layers, self.rules, b"candidate", [core.PROBE])
                self.assertEqual((("codex", reason),), result.views[0].errors)
                self.assertEqual((check.Row(core.PROBE, "Unknown", "Unknown"),), result.views[0].rows)
                self.assertNotIn("private-fixture", repr(result))
        self.assertEqual(self.before, tree(self.base))

    def test_invalid_check_output_and_isolated_process(self):
        layers = (("project", self.rules.parent),)
        for response in (b"not json", b"{}", b'{"decision":"other"}', b'{"matchedRules":[{}]}'):
            with (self.subTest(response=response), mock.patch.dict(os.environ, self.env, clear=True),
                  mock.patch.object(check.shutil, "which", return_value="codex"),
                  mock.patch.object(check.subprocess, "run", return_value=mock.Mock(stdout=response)) as run):
                result = check.compare(layers, self.rules, b"candidate", [core.PROBE])
                self.assertEqual((("codex", "failed"),), result.views[0].errors)
                args, kwargs = run.call_args
                self.assertEqual(["execpolicy", "check"], args[0][1:3])
                self.assertEqual(["--", *core.PROBE], args[0][-3:])
                self.assertNotEqual(self.env["CODEX_HOME"], kwargs["env"]["CODEX_HOME"])
                self.assertFalse(Path(kwargs["cwd"]).exists())
                self.assertNotIn("shell", kwargs)

    def test_changed_other_layer_requires_fresh_preview(self):
        def edited(_):
            if not self.config.exists():
                return "SAVE"
            self.sentinels[2].write_bytes(b"changed")
            return "INSTALL"

        with mock.patch.object(check.shutil, "which", return_value=None):
            rc, out = self.terminal("--pilot", answers=edited)
        self.assertNotEqual(0, rc)
        self.assertIn("layers changed", out)
        self.assertTrue(self.config.exists())
        self.assertFalse(self.rules.exists())

    def test_core_states_and_probe_evidence(self):
        with (mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(check.shutil, "which", return_value=None)):
            scope = core.resolve_scope("project", self.work)
            plan = core.preview(scope, core.PILOT, {})
            self.assertEqual(core.Status(core.State.GENERATED, 14, 0), plan.status)
            self.assertEqual(self.before, tree(self.base))
            with self.assertRaises(core.C.Failure):
                core.create_approved(plan, 1)
            core.create_approved(plan, 0)
            core.create_approved(plan, 1)
            installed = core.preview(scope, core.PILOT, {})
            self.assertEqual(core.Status(core.State.INSTALLED, 14, 14), installed.status)
            decisions = core.verify(scope)
        for fresh, control, probe in ((False, "direct", "native_prompt"), (True, None, "native_prompt"),
                                      (True, "direct", "native_block"), (True, "direct", "auto_review")):
            status = core.runtime_status(decisions, fresh=fresh, control=control, probe=probe)
            self.assertEqual(core.State.UNKNOWN, status.state)
            self.assertEqual(14, status.unknown)
        for expected, observed in (("prompt", "native_prompt"), ("forbidden", "native_block")):
            decisions[core.PROBE] = expected
            status = core.runtime_status(decisions, fresh=True, control="direct", probe=observed)
            self.assertEqual(core.Status(core.State.VERIFIED, 14, 14, 1), status)
            self.assertEqual(13, status.unknown)
        decisions.pop(core.PROBE)
        self.assertEqual(0, core.runtime_status(decisions, fresh=True, control="direct", probe="native_prompt").verified)

    def test_verify_owner_only_read_only_no_persistent_attestation(self):
        self.real_cli = True
        self.install_pilot()
        installed = tree(self.base)
        self.assertNotEqual(0, self.cli("--verify", stdin="YES\nYES\n1\n").returncode)
        for answers, verified in ((["YES", "YES", "1"], 1), (["YES", "YES", ""], 0), ([""], 0)):
            rc, out = self.terminal("--verify", answers=answers, apply=False)
            self.assertEqual(0, rc, out)
            self.assertIn(f"Verified {verified}", out)
            self.assertIn(f"Unknown {14 - verified}", out)
        self.assertIn("Verified 0", self.cli("--check").stdout)
        self.assertEqual(installed, tree(self.base))

    def test_user_vs_combined_overlay_using_real_cli(self):
        if not shutil.which("codex", path=self.env["PATH"]):
            self.skipTest("codex unavailable, CLI integration unverified")
        workspace = self.base / "workspace"
        project = workspace / self.work.name
        workspace.mkdir()
        self.work.rename(project)
        user_rules = self.user_paths()[1].parent
        user_rules.mkdir(parents=True)
        (user_rules / "example.rules").write_text('prefix_rule(pattern = ["git"], decision = "allow")\n', encoding="utf-8", newline="\n")
        rules = workspace / ".codex" / "rules"
        rules.mkdir(parents=True)
        (rules / "example.rules").write_text('prefix_rule(pattern = ["git", "commit"], decision = "prompt")\n', encoding="utf-8", newline="\n")
        (project / ".codex/rules/other.rules").write_text('prefix_rule(pattern = ["git", "push"], decision = "forbidden")\n', encoding="utf-8", newline="\n")
        before = tree(self.base)
        with mock.patch.dict(os.environ, self.env, clear=True):
            scope = core.resolve_scope("user", project)
            plan = core.preview(scope, core.PILOT, {})
        user, combined = plan.comparison.views
        self.assertEqual(("user", "workspace", "project"), combined.layers)
        self.assertFalse(user.errors or combined.errors, (user.errors, combined.errors))
        self.assertIn(check.Row(("git", "commit"), "allow", "prompt"), user.rows)
        self.assertIn(check.Row(("git", "commit"), "prompt", "prompt"), combined.rows)
        self.assertIn(check.Row(("git", "status"), "allow", "allow"), combined.rows)
        self.assertIn(check.Row(("git", "push"), "forbidden", "forbidden"), combined.rows)
        self.assertIn(check.Row(core.CONTROL, "unmatched", "unmatched"), combined.rows)
        self.assertEqual(before, tree(self.base))

    def test_cli_policy_decisions_no_commands_executed(self):
        binary = shutil.which("codex", path=self.env["PATH"])
        if not binary:
            self.skipTest("codex unavailable, CLI integration unverified")
        self.install_pilot()
        for argv, expected in ((["git", "push"], "prompt"), (["git", "commit"], "prompt"),
                               (["npm", "install"], "prompt"), (["rm", "sample"], "prompt"),
                               (["echo", "APK_ASK"], "prompt"), (["echo", "APK_CONTROL"], None),
                               (["git", "status"], None), (["npm", "test"], None)):
            with self.subTest(argv=argv):
                proc = subprocess.run([binary, "execpolicy", "check", "--rules", str(self.rules), "--", *argv],
                                      env=self.env, cwd=self.base, capture_output=True, timeout=20, check=True)
                self.assertEqual(expected, json.loads(proc.stdout).get("decision"))


if __name__ == "__main__":
    unittest.main()
