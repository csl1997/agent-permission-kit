"""Exercise both offline reports with disposable settings and output directories."""

from contextlib import redirect_stderr, redirect_stdout
from html import escape
from html.parser import HTMLParser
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
import codex_rule_check as check
import review_claude_code as claude
import review_html as report
import setup_codex as codex


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.attrs, self.rows = [], [], []
        self.tones = {}
        self.in_row = False
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs.extend(attrs)
        if tag == "tr":
            self.rows.append([])
            self.in_row = True
        elif tag == "span" and self.in_row:
            self.tones.setdefault(self.rows[-1][0], []).append(dict(attrs)["class"])

    def handle_endtag(self, tag):
        if tag == "tr":
            self.in_row = False

    def handle_data(self, data):
        if self.in_row and data.strip():
            self.rows[-1].append(data.strip())

    def row(self, name):
        row, = [r for r in self.rows if r and r[0] == name]
        return row


class ReviewHTMLTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "fake-home"
        self.project = self.root / "private-repo"
        self.home.mkdir()
        self.project.mkdir()
        self.output = self.root / "private-output.html"
        self.enterContext(patch.dict(os.environ, isolated_env({
            "HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": os.environ.get("PATH", os.defpath),
            "CODEX_HOME": str(self.home / "codex-data"), "CLAUDE_CONFIG_DIR": str(self.home / "claude-data"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CEILING_DIRECTORIES": str(self.root),
        }), clear=True))
        subprocess.run(["git", "init", "-q", "--template=", str(self.project)], check=True, capture_output=True)

    def cli(self, module, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch("builtins.input", side_effect=AssertionError):
            code = module.main(["--project", str(self.project), *map(str, args)])
        self.assertEqual(status, code, err.getvalue())
        return out.getvalue(), err.getvalue()

    def page(self, platform, lang):
        text = self.output.read_text(encoding="utf-8")
        self.assertIn(platform, text)
        page = Page(text)
        self.assertIn(("lang", lang), page.attrs)
        self.assertGreaterEqual(page.tags.count("section"), 3)
        self.assertNotIn("private-", text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("/bin/bash", text)
        self.assertNotIn("prefix_rule(", text)
        self.assertFalse({"script", "link", "iframe", "img", "object", "form", "base"} & set(page.tags))
        self.assertFalse(any(k in ("href", "src") or k.startswith("on") for k, _ in page.attrs))
        for token in ("http:", "https:", "file:", "@import", "url("):
            self.assertNotIn(token, text.lower())
        self.assertIn("default-src 'none'", text)
        return text, page

    def test_codex_combined_view_sources_and_guarded_comparison(self):
        scope = codex.core.resolve_scope("project", self.project)
        scope.rules.parent.mkdir(parents=True)
        raw = codex.core.policy(scope, codex.core.PILOT, {}).encode()
        scope.rules.write_text(codex.core.translate(raw, scope.config.parent).rules, encoding="utf-8", newline="\n")
        old = scope.rules.read_bytes()
        user = self.home / "codex-data/rules/private-rule.rules"
        user.parent.mkdir(parents=True)
        user.write_bytes(b"private-pattern")

        def decide(binary, paths, command, *args):
            files = [p.read_bytes() for p in paths]
            if command in (("git", "status"), ("git", "commit")):
                return "prompt" if old in files else "allow"
            if command == ("rm",):
                return "forbidden" if any(b"forbidden" in f for f in files) else "prompt"
            return "unmatched"

        with (patch.object(check.shutil, "which", return_value="codex"),
              patch.object(check, "decision", side_effect=decide),
              patch.object(codex.review, "inspect", wraps=codex.review.inspect) as inspect):
            self.cli(codex, "--review", "--guarded", "--lang", "zh", "--html", self.output)
            inspect.assert_called_once()
        text, page = self.page("Codex", "zh-CN")
        self.assertIn("去掉本工具规则后", text)
        self.assertIn("禁止预设", text)
        self.assertEqual(["git status", "询问（项目级）", "明确允许", "明确允许"], page.row("git status"))
        self.assertIn("缺少保护", page.row("git push")[1])
        self.assertIn("禁止", page.row("rm")[-1])
        self.assertIn("git commit", text)
        self.assertIn("重新获得允许", text)
        self.assertIn("沙箱", text)
        self.assertEqual(old, scope.rules.read_bytes())
        self.assertEqual(b"private-pattern", user.read_bytes())
        self.assertFalse(scope.config.exists())

    def test_codex_without_kit_is_neutral_when_current_guards_are_intact(self):
        scope = codex.core.resolve_scope("project", self.project)
        scope.rules.parent.mkdir(parents=True)
        scope.rules.write_bytes(b"kit")

        def decide(binary, paths, command, *args):
            return "prompt" if paths and command in codex.review.GUARDS else "unmatched"

        for lang, locale, warning in (("zh", "zh-CN", "缺少保护"), ("en", "en", "No protection")):
            self.output = self.root / f"{lang}.html"
            with (patch.object(check.shutil, "which", return_value="codex"),
                  patch.object(check, "decision", side_effect=decide)):
                self.cli(codex, "--review", "--lang", lang, "--html", self.output)
            text, page = self.page("Codex", locale)
            self.assertIn('<b class="good">03</b>', text)
            for command in codex.review.GUARDS:
                name = codex.sample_label(command)
                self.assertEqual(["good", "neutral"], page.tones[name])
                self.assertNotIn(warning, page.row(name)[2])

    def test_codex_missing_cli_still_exports_unknown_without_assuming_kit_installed(self):
        with patch.object(check.shutil, "which", return_value=None):
            self.cli(codex, "--review", "--html", self.output)
        text, page = self.page("Codex", "en")
        self.assertEqual(["npm test", "Unknown"], page.row("npm test"))
        self.assertIn("not found on PATH", text)
        self.assertNotIn("Without kit file", text)
        self.assertNotIn("No protection", text)

    def test_claude_fragment_unknown_warnings_and_no_raw_settings(self):
        user = self.home / ".claude/settings.json"
        user.parent.mkdir()
        user.write_text(json.dumps({"env": {"marker": "private-env"}, "permissions": {
            "defaultMode": "bypassPermissions", "allow": ["Bash", "Read(./private-marker)"],
            "deny": ["Bash(git status)", "Bash(git commit *)", "Bash(echo private-command)"]}}), encoding="utf-8", newline="\n")
        fragment = self.root / "private-extra.json"
        fragment.write_text(json.dumps({"permissions": {"ask": ["Bash(git push *)", "Edit(*)"]}}), encoding="utf-8", newline="\n")
        before = user.read_bytes(), fragment.read_bytes()
        self.cli(claude, "--lang", "zh", "--settings", fragment, "--html", self.output)
        text, page = self.page("Claude Code", "zh-CN")
        self.assertEqual("禁止（用户级）", page.row("git status")[1])
        self.assertEqual("询问（指定片段）", page.row("git push origin main")[-1])
        self.assertEqual(["risk", "good"], page.tones["git push origin main"])
        self.assertEqual("Unknown", page.row("Edit README.md")[-1])
        for label in ("放行范围过宽", "bypassPermissions", "另有受限样例", "缺少保护", "未经过 Claude Code"):
            self.assertIn(label, text)
        self.assertEqual(before, (user.read_bytes(), fragment.read_bytes()))

    def test_claude_explicit_html_does_not_load_an_implicit_fragment(self):
        path = self.project / ".claude" / claude.G.SETTINGS_NAME
        path.parent.mkdir()
        path.write_text('{"permissions":{"deny":["Bash"]}}', encoding="utf-8", newline="\n")
        self.cli(claude, "--html", self.output)
        text, page = self.page("Claude Code", "en")
        self.assertEqual(["git status", "no rule match"], page.row("git status"))
        self.assertNotIn("With fragment", text)
        self.assertIn("Not verified in Claude Code", text)

    def test_unreadable_fragment_preserves_current_decisions_and_masks_path(self):
        layer = self.project / ".claude/settings.json"
        layer.parent.mkdir()
        layer.write_text('{"permissions":{"ask":["Bash(npm test)"]}}', encoding="utf-8", newline="\n")
        self.cli(claude, "--settings", self.root / "private-missing.json", "--html", self.output)
        text, page = self.page("Claude Code", "en")
        self.assertIn("cannot read or validate settings", text)
        self.assertEqual(["npm test", "ask (shared project)", "Unknown"], page.row("npm test"))
        self.assertEqual(["git status", "no rule match", "Unknown"], page.row("git status"))

    def test_all_dynamic_text_including_column_attributes_is_escaped(self):
        payload = '''</title><script>alert("x")</script><img src='x' onerror="x">&'''
        page = report.render(say=lambda en, zh: en, platform=payload, scope=payload,
                             columns=[payload], groups=([(payload, [("deny", payload)])], [], [], []),
                             notes=[payload], footer=payload)
        self.assertNotIn(payload, page)
        self.assertGreaterEqual(page.count(escape(payload)), 8)
        parsed = Page(page)
        self.assertIn(("data-label", payload), parsed.attrs)
        self.assertFalse({"script", "img"} & set(parsed.tags))
        self.assertFalse(any(name.startswith("on") for name, _ in parsed.attrs))

    def test_without_html_neither_cli_invokes_the_writer(self):
        with patch.object(report, "export", side_effect=AssertionError), patch.object(check.shutil, "which", return_value=None):
            for module, args in [(claude, ()), (codex, ("--review",))]:
                out, err = self.cli(module, *args)
                self.assertNotIn("HTML", out)
                self.assertEqual("", err)
        self.assertFalse(self.output.exists())

    def test_codex_requires_review_and_cannot_combine_with_apply(self):
        for args in ([], ["--review", "--apply"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                codex.main(["--html", str(self.output), *args])
            self.assertNotEqual(0, stopped.exception.code)
        self.assertFalse(self.output.exists())

    def test_refuses_existing_targets_and_never_overwrites_content(self):
        self.output.write_bytes(b"keep")
        with patch.object(check.shutil, "which", return_value=None):
            for module, args in [(claude, ()), (codex, ("--review",))]:
                out, err = self.cli(module, *args, "--html", self.output, status=1)
                self.assertNotIn("saved and verified", out)
                self.assertNotIn(str(self.output), err)
                self.assertEqual(b"keep", self.output.read_bytes())

    def test_refuses_config_dirs_account_names_and_wrong_extensions(self):
        for part in (".codex", ".CLAUDE", ".credentials.json", ".claude.json", "codex-data", "claude-data"):
            directory = self.home / part
            directory.mkdir(exist_ok=True)
            with self.subTest(part=part):
                self.cli(claude, "--html", directory / "report.html", status=1)
                self.assertEqual([], list(directory.iterdir()))
        for name in ("bad.htm", "bad.html.txt", ".claude.json", ".credentials.json", "missing/out.html",
                     "private-repo/../out.html"):
            self.cli(claude, "--html", self.root / name, status=1)
        self.assertFalse((self.root / "missing").exists())
        self.assertFalse((self.root / "out.html").exists())

    def test_refuses_dangling_link_and_directory_link(self):
        missing = self.root / "target.html"
        symlink(self.output, missing)
        alias = self.root / "alias"
        symlink(alias, self.project, target_is_directory=True)
        for target in (self.output, alias / "target.html"):
            self.cli(claude, "--html", target, status=1)
        self.assertTrue(self.output.is_symlink())
        self.assertFalse(missing.exists())
        self.assertFalse((self.project / "target.html").exists())

    def test_competing_create_preserves_the_other_file(self):
        original = report.C.install

        def competing(*args, **kwargs):
            self.output.write_bytes(b"other writer")
            return original(*args, **kwargs)

        with patch.object(report.C, "install", side_effect=competing):
            self.cli(claude, "--html", self.output, status=1)
        self.assertEqual(b"other writer", self.output.read_bytes())

    def test_readback_mismatch_is_reported_and_never_claims_success(self):
        with patch.object(report.C, "readback", return_value=b"different") as readback:
            out, err = self.cli(claude, "--html", self.output, status=1)
        readback.assert_called_once_with(self.output)
        self.assertIn("verify", err)
        self.assertNotIn("saved and verified", out)


if __name__ == "__main__":
    unittest.main()
