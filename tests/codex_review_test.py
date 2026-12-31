"""Isolated command comparisons and first-install guardrails. No live profiles or actions."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from .cli_runner import isolated_env
else:
    from cli_runner import isolated_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import codex_review as review
import codex_rule_check as check
import codex_setup_core as core
import setup_codex as wizard


class ReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home, self.work = self.root / "home", self.root / "work"
        self.repo = self.work / "repo"
        self.repo.mkdir(parents=True)
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, isolated_env({
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.home / "codex"), "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root),
        }), clear=True))
        subprocess.run(["git", "init", "-q", "--template=", str(self.repo)], check=True)
        self.scope = core.resolve_scope("user", self.repo, self.work)
        self.layers = dict(self.scope.layers)

    def tree(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def put(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def seed(self, choices):
        raw = core.policy(self.scope, choices, {}).encode()
        self.put(self.scope.config, raw)
        self.put(self.scope.rules, core.translate(raw, self.scope.config.parent).rules.encode())

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), patch("builtins.input", side_effect=AssertionError):
            code = wizard.main(["--scope", "user", "--project", str(self.repo), "--workspace", str(self.work), *args])
        self.assertEqual(0, code, output.getvalue())
        return output.getvalue()

    def terminal(self, *args, answers):
        with (redirect_stdout(io.StringIO()) as out, patch.object(out, "isatty", return_value=True),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch("builtins.input", side_effect=answers) as ask):
            code = wizard.main(["--project", str(self.repo), "--workspace", str(self.work), *args])
        self.assertEqual(0, code, out.getvalue())
        self.assertEqual(len(answers), ask.call_count)
        return out.getvalue()

    def test_home_setup_preserves_the_preview_and_shortcuts(self):
        before = self.tree()
        with (patch.object(check.shutil, "which", return_value=None),
              patch.object(review, "inspect", side_effect=AssertionError)):
            for choice in ("", "1"):
                out = self.terminal(answers=[choice, "2", "2"])
                self.assertIn(str(self.scope.config), out)
                self.assertEqual(6, out.count("+prefix_rule("))
            self.assertEqual(6, self.terminal("--defaults", answers=[]).count("+prefix_rule("))
        self.assertEqual(before, self.tree())

    def test_home_review_and_shortcut_share_one_snapshot_per_run(self):
        self.seed(core.DEFAULTS)
        before = self.tree()
        with (patch.object(check.shutil, "which", return_value=None),
              patch.object(check, "snapshot", wraps=check.snapshot) as snapshot,
              patch.object(core, "preview", side_effect=AssertionError),
              patch.object(core, "current", side_effect=AssertionError),
              patch.object(core, "create_approved", side_effect=AssertionError)):
            brief = self.terminal("--lang", "zh", answers=["3", "2", ""])
            self.assertIn("1/2", brief)
            self.assertNotIn("手动 / 自动", brief)
            self.assertIn("Unknown", brief)
            self.assertIn("PATH", brief)
            full = self.terminal("--lang", "zh", "--review", answers=["1"])
            self.assertIn(brief[brief.index("只读体检"):], full)
            self.assertNotIn("手动 / 自动*", full)
            self.assertNotIn("echo APK_ASK", full)
            unknown, = [line for line in brief.splitlines() if "git status" in line]
            self.assertTrue(unknown.startswith("Unknown"))
            self.assertIn("git status、git add", unknown)
            self.assertEqual(2, snapshot.call_count)
            self.assertNotIn("SAVE", full)
        self.assertEqual(before, self.tree())

    def test_only_an_unscoped_plain_review_follows_a_user_only_install(self):
        self.seed(core.DEFAULTS)
        project = core.resolve_scope("project", self.repo, self.work)
        with patch.object(check.shutil, "which", return_value=None):
            self.assertEqual(self.scope, review.inspect(project, prefer_installed=True).scope)
            self.assertEqual(project, review.inspect(project).scope)
            self.assertEqual(project, review.inspect(project, prefer_installed=True, guarded=True).scope)
            self.put(project.rules, self.scope.rules.read_bytes())
            self.assertEqual(project, review.inspect(project, prefer_installed=True).scope)

    def test_diagnosis_groups_only_known_current_decisions(self):
        rows = [check.Row(("git", "status"), "prompt", "allow", ("project",), without="unmatched"),
                check.Row(("npm", "test"), "forbidden", "forbidden", ("user",), without="forbidden"),
                check.Row(("python3", "-m", "unittest"), "allow", "prompt"),
                check.Row(("cat", "README.md"), "unmatched", "prompt"),
                check.Row(("rm",), "prompt", "forbidden"),
                check.Row(("git", "clean"), "forbidden", "forbidden"),
                check.Row(("git", "push"), "allow", "forbidden"),
                check.Row(("unlink",), "unmatched", "forbidden"),
                check.Row(check.SHELL_WRITE, "Unknown", "prompt"),
                check.Row(("git", "rm"), "Unknown", "forbidden"),
                check.Row(core.PROBE, "prompt", "prompt")]
        groups = review.diagnose(rows)
        self.assertEqual(tuple(rows[:2]), groups.interrupted)
        self.assertEqual(tuple(rows[2:4]), groups.clear)
        self.assertEqual(tuple(rows[4:6]), groups.guarded)
        self.assertEqual(tuple(rows[6:8]), groups.unguarded)
        self.assertEqual(tuple(rows[8:10]), groups.unknown)

    def test_combined_diagnosis_shows_layers_and_results_without_one_file(self):
        self.put(self.scope.rules, b"kit")
        self.put(self.layers["workspace"] / "other.rules", b"other")
        before = self.tree()

        def decide(binary, paths, command, *args):
            files = {p.read_bytes() for p in paths}
            if b"kit" in files and command in (("git", "status"), ("rm",)):
                return "prompt"
            if b"other" in files and command == ("python3", "-m", "unittest"):
                return "forbidden"
            return "allow" if command == ("git", "push") else "unmatched"

        with (patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", side_effect=decide)):
            out = self.terminal("--lang", "zh", answers=["2", ""])
            full = self.terminal("--review", "--lang", "zh", answers=["1"])
            self.assertIn(out[out.index("只读体检"):], full)
            self.assertNotIn("手动 / 自动", out)
            lines = out.splitlines()
            self.assertIn(self.scope.rules.name, out)
            self.assertIn("现在 → 去掉本工具规则后", out)
            for text, values in [("git status", ("询问（用户级）", "→ 无规则拦截")),
                                 ("python3 -m unittest", ("禁止（工作区）", "→ 仍禁止")),
                                 ("npm test", ("无规则拦截",)), ("git push", ("注意", "明确允许"))]:
                row, = [line for line in lines if text in line]
                for value in values:
                    self.assertIn(value, row)
            self.assertNotIn("echo APK_ASK", out)
            self.assertEqual(1, full.count("echo APK_ASK"))
            user_table, combined_table = full.split("手动 / 自动*")[1:]
            self.assertIn("git status", user_table)
            self.assertNotIn("git status", combined_table)
            self.assertIn("python3 -m unittest", combined_table)
            en = self.terminal("--review", answers=[""])
            self.assertIn("now -> without kit file", en)
            self.assertIn("-> no rule match", en)
            rows = [line for line in en.splitlines() if line.startswith(("  git status ", "  python3 -m unittest "))]
            self.assertEqual(2, len(rows))
            self.assertEqual(rows[0].index("->"), rows[1].index("->"))
        self.assertEqual(before, self.tree())

    def test_existing_rules_without_kit_show_current_decisions_only(self):
        self.put(self.layers["workspace"] / "local.rules", b"other")

        def decide(binary, paths, command, *args):
            return "prompt" if paths and command == ("npm", "test") else "unmatched"

        with (patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", side_effect=decide)):
            for lang, notice, action in (("zh", "未检测到本工具规则", "询问（工作区）"),
                                         ("en", "No kit rules", "ask (workspace)")):
                out = self.terminal("--lang", lang, "--review", answers=[""])
                self.assertIn(notice, out)
                row, = [line for line in out.splitlines() if "npm test" in line]
                self.assertTrue(row.endswith(action))
                for text in ("→", "->", "移除", "去掉", "without kit file", "git commit", "npm install"):
                    self.assertNotIn(text, out)

    def test_unreadable_target_cannot_be_reported_as_absent(self):
        snapshot = check.Snapshot({}, (("user", "unreadable"),))
        with patch.object(check, "snapshot", return_value=snapshot):
            out = self.terminal("--lang", "zh", "--review", "--scope", "user", answers=[""])
        self.assertIn("Unknown · 用户级", out)
        self.assertNotIn("未检测到本工具规则", out)
        self.assertNotIn("→", out)

    def test_optional_hint_only_for_current_restrictions(self):
        self.seed(core.PILOT)
        choices = {("git", "commit"): "prompt", ("npm", "install"): "forbidden"}

        def decide(binary, paths, command, *args):
            return choices.get(command, "unmatched") if paths else "unmatched"

        with (patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", side_effect=decide)):
            for lang in ("zh", "en"):
                out = self.terminal("--review", "--lang", lang, answers=[""])
                hint, = [line for line in out.splitlines() if "git commit" in line or "npm install" in line]
                self.assertIn("git commit", hint)
                self.assertIn("npm install", hint)
                self.assertIn("1", hint)
            choices[("git", "commit")] = "allow"
            choices[("npm", "install")] = "unmatched"
            out = self.terminal("--review", answers=[""])
            self.assertNotIn("git commit", out)
            self.assertNotIn("npm install", out)

    def test_guarded_tty_shows_table_and_both_diffs_without_input(self):
        self.seed(core.PILOT)
        before = self.tree()
        with (patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", return_value="unmatched")):
            out = self.terminal("--review", "--scope", "user", "--guarded", answers=[])
        self.assertEqual(1, out.count("Ask / Auto*"))
        self.assertIn("Guarded", out)
        self.assertEqual(2, out.count("+++ "))
        self.assertEqual(before, self.tree())

    def test_guarded_has_no_native_allow_or_prompt_and_does_not_change_defaults(self):
        before = self.tree()
        with patch.object(check.shutil, "which", return_value=None):
            plan = core.preview(self.scope, core.GUARDED, {})
            self.assertEqual({p: "forbidden" for p in (*core.PREFIXES["delete_non_temp"], ("git", "push"))},
                             plan.decisions)
            self.assertEqual({"prompt"}, set(core.preview(self.scope, core.PILOT, {}).decisions.values()))
            self.assertEqual(2, self.cli("--guarded").count("--- /dev/null"))
            with patch("builtins.input", return_value="5"), redirect_stdout(io.StringIO()):
                args = type("Menu", (), dict(draft_stdin=False, pilot=False, defaults=False, guarded=False))
                self.assertEqual((core.GUARDED, {}), wizard.select_rules(args, lambda en, zh: zh))
        self.assertEqual(before, self.tree())

    def test_reviewer_routes_are_simulated_without_claiming_popup_or_execution(self):
        self.assertEqual(("user_review", "auto_review"), review.routes("prompt"))
        for rule, expected in [("allow", "outside_sandbox"), ("unmatched", "platform"),
                               ("forbidden", "blocked"), ("Unknown", "unknown")]:
            self.assertEqual((expected, expected), review.routes(rule))

    def test_review_rejects_writes_or_ambiguous_mode(self):
        before = self.tree()
        for args in (["--apply"], ["--guarded", "--apply"], ["--draft-stdin"], ["--check"],
                     ["--verify"], ["--pilot"], ["--defaults"]):
            with self.assertRaises(SystemExit), patch.object(sys, "stderr", io.StringIO()):
                wizard.main(["--review", *args])
        self.assertEqual(before, self.tree())

    def test_guarded_first_install_still_requires_both_confirmations_and_refuses_replacement(self):
        def apply(*answers):
            with (patch.object(check.shutil, "which", return_value=None),
                  patch.object(wizard, "clear_pending_input"), patch("builtins.input", side_effect=answers),
                  patch.object(sys.stdin, "isatty", return_value=True),
                  redirect_stdout(io.StringIO()) as out, patch.object(out, "isatty", return_value=True),
                  patch.object(sys, "stderr", io.StringIO())):
                return wizard.main(["--scope", "user", "--project", str(self.repo), "--workspace",
                                    str(self.work), "--apply", "--guarded"])

        before = self.tree()
        self.assertEqual(1, apply(""))
        self.assertEqual(before, self.tree())
        self.assertEqual(1, apply("SAVE", ""))
        self.assertTrue(self.scope.config.exists())
        self.assertFalse(self.scope.rules.exists())
        self.assertEqual(0, apply("INSTALL"))
        self.assertEqual({"forbidden"}, set(core.verify(self.scope).values()))
        self.assertFalse((self.home / "codex" / "config.toml").exists())
        self.assertFalse((self.repo / "AGENTS.md").exists())
        self.seed(core.PILOT)
        installed = self.tree()
        self.assertEqual(1, apply("SAVE", "INSTALL"))
        self.assertEqual(installed, self.tree())

    def test_summary_keeps_unknown_and_new_blocks_separate_from_remaining_reviews(self):
        rows = [check.Row(("rm",), "prompt", "forbidden", without="unmatched"),
                check.Row(("git", "commit"), "prompt", "allow", without="allow"),
                check.Row(("npm", "ci"), "prompt", "unmatched", without="unmatched"),
                check.Row(check.SHELL_WRITE, "prompt", "prompt", without="prompt"),
                check.Row(("other",), "Unknown", "Unknown", without="Unknown")]
        self.assertEqual((4, 1, 1, 1, 1), review.summary(rows))

    def test_removal_and_switch_can_expose_different_allows(self):
        row = check.Row(("git", "push"), "prompt", "forbidden", without="allow")
        self.assertEqual(("without",), review.exposes_allow(row))
        same = check.Row(("git", "push"), "prompt", "prompt", without="allow")
        self.assertEqual(("without",), review.exposes_allow(same))
        both = check.Row(("git", "commit"), "prompt", "allow", without="allow")
        self.assertEqual(("without", "guarded"), review.exposes_allow(both))
        self.assertFalse(review.exposes_allow(check.Row(("git", "push"), "Unknown", "Unknown", without="Unknown")))

    def test_rules_only_snapshot_simulates_only_known_rules_and_never_invents_a_policy(self):
        config = core.policy(self.scope, core.PILOT, {}).encode()
        raw = core.translate(config, self.scope.config.parent).rules.encode()
        self.put(self.scope.rules, raw)
        with patch.object(check.shutil, "which", return_value=None):
            before = self.tree()
            r = review.inspect(self.scope, guarded=True)
            self.assertTrue(r.rules_only)
            self.assertFalse(r.refused)
            self.assertEqual(1, len(r.diffs))
            self.assertIn(str(self.scope.rules), r.diffs[0])
            self.assertNotIn(str(self.scope.config), r.diffs[0])
            self.assertEqual(before, self.tree())
            self.put(self.scope.rules, raw + b"# personal\n")
            self.assertTrue(review.inspect(self.scope, guarded=True).refused)

    def test_unreadable_workspace_keeps_known_user_baseline(self):
        self.seed(core.PILOT)
        other = self.layers["workspace"] / "bad.rules"
        self.put(other, b"private-sentinel")
        original = core.C.inspect

        def fail(path, *args, **kwargs):
            if Path(path) == other:
                raise PermissionError
            return original(path, *args, **kwargs)

        with (patch.object(core.C, "inspect", side_effect=fail),
              patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", return_value="prompt")):
            result = review.inspect(self.scope)
        user, combined = result.views
        self.assertFalse(user.errors)
        self.assertEqual((("workspace", "unreadable"),), combined.errors)
        self.assertTrue(all(r.without == r.before == r.after == "Unknown" for r in combined.rows))
        self.assertNotIn("private-sentinel", repr(result))
        with redirect_stdout(io.StringIO()) as out:
            wizard.show_diagnosis(result, lambda en, zh: zh)
        output = out.getvalue()
        self.assertIn("Unknown · 工作区", output)
        self.assertNotIn("private-sentinel", output)
        self.assertTrue(all("Unknown" in line for line in output.splitlines()
                            if "git status" in line or "git push" in line))

    def test_personal_policy_is_never_read_during_plain_review(self):
        self.seed(core.PILOT)
        with (patch.object(core, "current", side_effect=AssertionError),
              patch.object(check.shutil, "which", return_value=None)):
            self.assertFalse(review.inspect(self.scope).diffs)

    def test_no_proposal_for_mismatched_pair_or_existing_policy_alone(self):
        self.put(self.scope.config, core.policy(self.scope, core.PILOT, {}).encode())
        with patch.object(check.shutil, "which", return_value=None):
            self.assertTrue(review.inspect(self.scope, guarded=True).refused)
            basic = core.policy(self.scope, core.DEFAULTS, {}).encode()
            self.put(self.scope.rules, core.translate(basic, self.scope.config.parent).rules.encode())
            self.assertTrue(review.inspect(self.scope, guarded=True).refused)

    def test_no_cli_can_still_review_full_known_diffs(self):
        self.seed(core.PILOT)
        before = self.tree()
        with patch.object(check.shutil, "which", return_value=None):
            result = review.inspect(self.scope, guarded=True)
            self.assertEqual(2, len(result.diffs))
            self.assertTrue(all(view.errors == (("codex", "missing"),) for view in result.views))
            self.assertTrue(all(row.before == row.after == row.without == "Unknown"
                                for view in result.views for row in view.rows))
            for lang in ("en", "zh"):
                out = self.cli("--review", "--guarded", "--lang", lang)
                self.assertIn("Unknown", out)
                self.assertEqual(2, out.count("+++ "))
                self.assertNotIn("SAVE", out)
                self.assertNotIn("INSTALL", out)
        self.assertEqual(before, self.tree())

    def test_mixed_or_personal_files_are_never_echoed_or_replaced(self):
        self.seed(core.PILOT)
        for path in (self.scope.config, self.scope.rules):
            self.seed(core.PILOT)
            self.put(path, path.read_bytes() + b"# private-sentinel\n")
            before = self.tree()
            with patch.object(check.shutil, "which", return_value=None):
                result = review.inspect(self.scope, guarded=True)
                self.assertTrue(result.refused)
                self.assertFalse(result.diffs)
                out = self.cli("--review", "--guarded")
                self.assertNotIn("private-sentinel", out + repr(result))
                self.assertNotIn("+++ ", out)
            self.assertEqual(before, self.tree())

    @unittest.skipUnless(os.name == "posix" and shutil.which("codex"), "needs Codex execpolicy on POSIX")
    def test_real_cli_keeps_other_layers_and_exposes_unmasked_allow(self):
        self.seed(core.PILOT)
        self.put(self.layers["user"] / "extra.rules",
                 b'prefix_rule(pattern = ["git", "commit"], decision = "allow")\n')
        self.put(self.layers["workspace"] / "other.rules",
                 b'prefix_rule(pattern = ["bash"], decision = "prompt")\n'
                 b'prefix_rule(pattern = ["python3"], decision = "prompt")\n')
        self.put(self.layers["project"] / self.scope.rules.name,
                 b'prefix_rule(pattern = ["git", "commit"], decision = "prompt")\n')
        before = self.tree()
        result = review.inspect(self.scope, guarded=True)
        user, combined = result.views
        self.assertFalse(user.errors or combined.errors, (user.errors, combined.errors))
        rows = {r.command: r for r in combined.rows}
        commit = next(r for r in user.rows if r.command == ("git", "commit"))
        self.assertEqual(("prompt", "allow", "allow"), (commit.before, commit.without, commit.after))
        self.assertTrue(review.exposes_allow(commit))
        self.assertFalse(review.exposes_allow(rows[commit.command]))
        self.assertEqual("prompt", rows[commit.command].without)
        self.assertEqual(("user", "project"), rows[commit.command].restricting)
        for cmd in (check.SHELL_WRITE, ("python3", "-m", "unittest")):
            self.assertEqual(("workspace",), rows[cmd].restricting)
            self.assertEqual("prompt", rows[cmd].without)
        self.assertEqual("unmatched", rows[("cat", "README.md")].before)
        self.assertEqual("forbidden", rows[("git", "push")].after)
        self.assertEqual("forbidden", rows[("rm",)].after)
        self.assertEqual(before, self.tree())


if __name__ == "__main__":
    unittest.main()
