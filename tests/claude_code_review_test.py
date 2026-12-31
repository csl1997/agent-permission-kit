"""Offline Claude Code review with disposable homes, projects and permission fixtures."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from .cli_runner import isolated_env, symlink
else:
    from cli_runner import isolated_env, symlink

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import review_claude_code as R


class ClaudeReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home, self.repo = self.root / "home", self.root / "demo project"
        self.user = self.home / ".claude/settings.json"
        self.shared = self.repo / ".claude/settings.json"
        self.local = self.repo / ".claude/settings.local.json"
        self.fragment = self.shared.with_name(R.G.SETTINGS_NAME)
        self.home.mkdir()
        self.repo.mkdir()
        self.enterContext(patch.dict(os.environ, isolated_env({
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.home / ".claude"), "TMPDIR": str(self.root),
            "PATH": os.environ.get("PATH", os.defpath),
        }), clear=True))

    def put(self, path, **permissions):
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"permissions": permissions}), encoding="utf-8", newline="\n")

    def rows(self, settings=None):
        return R.review(self.repo, settings)[1]

    def cli(self, *args, lang="zh"):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output), patch("subprocess.Popen", side_effect=AssertionError):
            status = R.main(["--project", str(self.repo), "--lang", lang, *map(str, args)])
        self.assertEqual(0, status)
        return output.getvalue()

    def tree(self):
        return {p.relative_to(self.root): (p.lstat().st_size, p.lstat().st_mtime_ns)
                for p in self.root.rglob("*")}

    def test_missing_defaults_are_optional_no_settings_created(self):
        before = self.tree()
        self.assertTrue(all(row == (("unmatched", ()),) for row in self.rows().values()))
        text = self.cli()
        self.assertIn("注意 · 这些命令缺少保护", text)
        for token in ("Unknown", "→", "指定片段", "另有受限样例", "自动放行"):
            self.assertNotIn(token, text)
        self.assertEqual(before, self.tree())

    def test_precedence_across_layers_and_sources_at_winning_level(self):
        self.put(self.user, allow=["Bash(git *)", "Bash(npm test)"], deny=["Bash(git push *)"])
        self.put(self.shared, ask=["Bash(git:*)", "Bash(python3 -m unittest)"])
        self.put(self.local, deny=["Bash(git status)"], allow=["Bash(git add)", "Bash(git push origin main)"],
                 ask=["Bash(git add *)"])
        rows = self.rows()
        self.assertEqual((("deny", ("local",)),), rows["git status"])
        self.assertEqual((("ask", ("shared", "local")),), rows["git add"])
        self.assertEqual((("deny", ("user",)),), rows["git push origin main"])
        self.assertEqual((("allow", ("user",)),), rows["npm test"])
        self.assertEqual((("ask", ("shared",)),), rows["python3 -m unittest"])
        text = self.cli()
        self.assertIn("询问（项目共享、项目本地）", text)
        self.assertIn("禁止（项目本地）", text)
        self.assertIn("明确允许（用户级）", text)

    def test_exact_commands_are_not_prefixes_or_argument_guards(self):
        self.put(self.shared, ask=["Bash(rm)", "Bash(rmdi *)", "Bash(git clean:*)", "Bash(unlink *)"])
        rows = self.rows()
        for sample in ("rm sample.tmp", "rmdir scratch"):
            self.assertEqual("unmatched", rows[sample][0][0])
        for sample in ("git clean -f", "unlink sample.tmp"):
            self.assertEqual("ask", rows[sample][0][0])

    def test_push_with_arguments_needs_a_matching_prefix_or_full_command(self):
        self.put(self.user, deny=["Bash(git push)"])
        self.put(self.fragment, ask=["Bash(git push *)"])
        rows = self.rows(self.fragment)
        self.assertEqual((("unmatched", ()), ("ask", ("fragment",))), rows.get("git push origin main"))

    def test_file_samples_use_source_anchors_without_reading_target(self):
        self.put(self.user, deny=["Read(/README.md)"], allow=["Read(./*.md)"])
        self.put(self.shared, ask=["Edit(/README.md)"], deny=["Write(./src/**)"])
        self.put(self.local, deny=["Write(//" + (self.repo / "README.md").as_posix().lstrip("/") + ")"])
        rows = self.rows()
        if os.name == "nt":
            self.assertEqual("Unknown", rows["Read"][0][0])
        else:
            self.assertEqual((("allow", ("user",)),), rows["Read"])
            self.assertEqual((("ask", ("shared",)),), rows["Edit"])
            self.assertEqual((("deny", ("local",)),), rows["Write"])
        self.assertFalse((self.repo / "README.md").exists())

    def test_generated_fragment_only_if_explicit_and_cannot_weaken_deny(self):
        source = self.repo / "sample.toml"
        source.write_text('mode = "normal"\nworkspaces = ["."]\n[dangerous_categories.delete_non_temp]\n'
                          '[dangerous_categories.git_push]\n', encoding="utf-8", newline="\n")
        self.put(self.user, deny=["Bash(git push *)"])
        self.fragment.parent.mkdir()
        self.fragment.write_text(R.G.build(str(source)).snippet, encoding="utf-8", newline="\n")
        before = self.tree()
        current = self.rows()
        combined = self.rows(self.fragment)
        for sample in R.DANGEROUS:
            with self.subTest(sample=sample):
                self.assertEqual(current[sample], combined[sample][:1])
                if sample == "git push origin main":
                    self.assertEqual((("deny", ("user",)),) * 2, combined[sample])
                else:
                    self.assertEqual((("unmatched", ()), ("ask", ("fragment",))), combined[sample])
        self.assertNotIn("fragment", self.cli(lang="en"))
        text = self.cli("--settings", self.fragment, lang="en")
        self.assertIn("no rule match", text)
        self.assertIn("-> ask (fragment)", text)
        self.assertEqual(before, self.tree())

    def test_optional_and_comparison_columns_in_both_languages(self):
        self.put(self.local, allow=["Bash(git add)"], ask=["Bash(git commit *)"])
        self.put(self.fragment, deny=["Bash(npm install *)", "Bash(pip install *)", "Bash(git status)"])
        for lang, arrow, label in (("en", " -> ", "Also restricted"), ("zh", " → ", "另有受限样例")):
            lines = self.cli("--settings", self.fragment, lang=lang).splitlines()
            summary, = [line for line in lines if label in line]
            self.assertIn("1" + arrow + "3", summary)
            self.assertIn("git commit", summary)
            self.assertIn("npm install", summary)
            cells = [line.split(arrow)[0] for line in lines if line.startswith("  ") and arrow in line]
            self.assertEqual(len(R.ROUTINE) + len(R.DANGEROUS), len(cells))
            self.assertEqual(1, len({sum(2 if R.east_asian_width(c) in ("W", "F") else 1 for c in s) for s in cells}))

    def test_broad_allow_and_mode_warn_once_without_overriding_rule_results(self):
        for rule in ("Bash", "Bash(*)", "Edit(*)"):
            self.put(self.user, allow=[rule])
            self.put(self.local, defaultMode="bypassPermissions", deny=["Bash(git push *)"])
            text = self.cli()
            warning, = [line for line in text.splitlines() if "bypassPermissions" in line]
            self.assertIn("放行范围过宽", warning)
            self.assertIn(rule.split("(")[0], warning)
            self.assertNotIn("(*)", warning)
            rows = self.rows()
            self.assertEqual("deny", rows["git push origin main"][0][0])
            if rule == "Edit(*)":
                self.assertEqual("Unknown", rows["Edit"][0][0])
            else:
                self.assertEqual("allow", rows["git status"][0][0])

    def test_unsupported_patterns_do_not_invent_a_decision_or_hide_proven_deny(self):
        self.put(self.user, allow=["Bash(git status)", "Read"], ask=["Bash(git * --flag)", "Edit([ab]*)"],
                 deny=["Bash(git push origin main)", "mcp__demo__*", "mcp__*", "Task(agent)"])
        rows = self.rows()
        self.assertEqual("Unknown", rows["git status"][0][0])
        self.assertEqual("Unknown", rows["Edit"][0][0])
        self.assertEqual("allow", rows["Read"][0][0])
        self.assertEqual("deny", rows["git push origin main"][0][0])
        self.assertNotIn("--flag", self.cli())
        self.assertNotIn("缺少保护", self.cli())

    def test_uncertain_deny_takes_precedence_over_known_ask(self):
        self.put(self.user, deny=["Bash(git * --flag)"], ask=["Bash(git push *)"])
        self.put(self.shared, allow=["Bash(git *)", "Edit"])
        self.assertEqual(("Unknown", ()), self.rows()["git push origin main"][0])
        self.assertEqual(("allow", ("shared",)), self.rows()["Edit"][0])

    def test_damaged_settings_or_invalid_shape_are_unknown(self):
        self.user.parent.mkdir()
        for data in (b'{"hidden":', b'[]', b'\xff', b'{"permissions":{"allow":42}}',
                     b'{"permissions":{"deny":[null]}}', b'{"permissions":{"ask":[],"ask":[]}}',
                     b'{"permissions":{"defaultMode":false}}', b'{"permissions":NaN}', b' ' * (R.C.MAX_RULES + 1)):
            self.user.write_bytes(data)
            self.assertTrue(all(row == (("Unknown", ()),) for row in self.rows().values()))
            text = self.cli()
            self.assertIn("Unknown · 用户级", text)
            self.assertNotIn("hidden", text)
            self.assertNotIn("缺少保护", text)

    def test_unreadable_layer_never_exposes_exception(self):
        self.put(self.shared, allow=["Read"])
        with patch.object(R.C, "inspect", side_effect=PermissionError("hidden-error")):
            text = self.cli()
        self.assertIn("Unknown · 项目共享", text)
        self.assertNotIn("hidden-error", text)

    def test_uncertain_fragment_edit_is_listed_for_manual_review(self):
        self.put(self.fragment, allow=["Edit(*)"])
        text = self.cli("--settings", self.fragment)
        clear = text.split("2  日常操作畅通")[1].split("3  危险操作把关情况")[0]
        self.assertNotIn("Edit README.md", clear)
        manual = text.split("Unknown · 这些操作需要人工核对")[1]
        self.assertIn("Edit README.md", manual)
        self.assertIn("→ Unknown", manual)

    def test_bad_explicit_fragment_keeps_current_results(self):
        self.put(self.local, ask=["Bash(git status)"])
        for data in (None, "broken", "{}"):
            if data is not None:
                self.fragment.write_text(data, encoding="utf-8", newline="\n")
            self.assertEqual((("ask", ("local",)), ("Unknown", ())), self.rows(self.fragment)["git status"])
            text = self.cli("--settings", self.fragment)
            first, rest = text.split("2  日常操作畅通")
            self.assertIn("询问（项目本地）", first)
            self.assertIn("→ Unknown", first)
            self.assertNotIn("Read README.md", rest.split("3  危险操作把关情况")[0])

    def test_never_open_or_stat_account_files_even_when_explicit(self):
        self.put(self.shared, allow=["Read"])
        self.put(self.user, ask=["Bash(npm test)"])
        self.put(self.fragment, deny=["Write"])
        protected = (self.home / ".claude.json", self.user.with_name(".credentials.json"),
                     self.shared.with_name(".CREDENTIALS.JSON"))
        for path in protected:
            self.put(path, allow=["Bash"])
        original, lstat, opened = os.open, os.lstat, []

        def guarded(path, flags, *args, **kwargs):
            self.assertIn(Path(path), (self.user, self.shared))
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            opened.append(Path(path))
            return original(path, flags, *args, **kwargs)

        def checked(path, *args, **kwargs):
            self.assertNotIn(Path(path), protected)
            return lstat(path, *args, **kwargs)

        with patch("os.open", guarded), patch("os.lstat", checked):
            self.rows()
            self.assertEqual([self.user, self.shared], opened)
            for path in protected:
                self.assertEqual("Unknown", self.rows(path)["Read"][1][0])
                with self.assertRaises(ValueError):
                    R.review(path)

    def test_link_and_non_file_inputs_are_not_opened(self):
        target = self.home / ".claude.json"
        self.put(target, allow=["Bash"])
        self.local.parent.mkdir()
        self.local.mkdir()
        os.link(target, self.fragment)
        with patch("os.open", side_effect=AssertionError):
            self.assertTrue(all(layer.error for layer in R.review(self.repo, self.fragment)[0][2:]))

    def test_refuse_symlink_and_symlink_parent(self):
        target = self.home / ".credentials.json"
        self.put(target, allow=["Bash"])
        self.shared.parent.mkdir()
        symlink(self.shared, target)
        symlink(self.user.parent, self.shared.parent, target_is_directory=True)
        with patch("os.open", side_effect=AssertionError):
            layers, _ = R.review(self.repo)
        self.assertTrue(layers[0].error and layers[1].error)

    def test_real_entrypoint_never_runs_samples_or_echoes_custom_text_or_writes(self):
        self.user.parent.mkdir()
        self.user.write_text(json.dumps({"env": {"marker": "private-field"}, "hooks": {"marker": "private-hook"},
                                         "permissions": {"allow": ["Bash(echo private-rule)"],
                                                         "other": "private-permission"}}), encoding="utf-8", newline="\n")
        self.put(self.fragment, ask=["Bash(rm *)"])
        before = self.tree()
        result = subprocess.run([sys.executable, "-I", "-B", R.__file__,
                                 "--settings", str(self.fragment), "--lang", "zh"],
                                cwd=self.repo, capture_output=True, encoding="utf-8", check=True)
        self.assertEqual("", result.stderr)
        self.assertIn("询问（指定片段）", result.stdout)
        self.assertNotIn("private-", result.stdout)
        self.assertNotIn(str(self.root), result.stdout)
        self.assertEqual(before, self.tree())


if __name__ == "__main__":
    unittest.main()
