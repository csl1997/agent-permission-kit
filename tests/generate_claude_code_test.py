#!/usr/bin/env python3
"""Acceptance tests for tools/generate_claude_code.py and tools/install_claude_code.py.

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). CLI cases use main() and subprocesses with a
scratch HOME, working directory and bytecode prefix inside one physically resolved
temporary directory. All commands, hosts, paths and account contents are fakes; the
real ~/.claude is never read, and no model, Claude CLI or network is used.

Fixture helpers (config, learned, section, tree, Result) are reused from
generate_codex_test; its tests are not inherited. The config is TOML, the same
agent-permission.toml schema the Codex adapter reads.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_claude_code_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import ast
import contextlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .cli_runner import isolated_env, run_cli, symlink
else:
    from cli_runner import isolated_env, run_cli, symlink

ROOT = Path(__file__).resolve().parent.parent
GENERATE = ROOT / "tools" / "generate_claude_code.py"
INSTALL = ROOT / "tools" / "install_claude_code.py"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import generate_codex_test as CT  # noqa: E402  (module only: its test classes are not imported)
import generate_claude_code as G  # noqa: E402
import install_claude_code as I  # noqa: E402

SETTINGS_NAME = "agent-permission-kit.settings.json"
MARKER = "secret_marker"
LISTS = ("allow", "ask", "deny")
config, learned, section, tree, Result = CT.config, CT.learned, CT.section, CT.tree, CT.Result
FUTURE, AT = CT.FUTURE, CT.AT


def edit_anchor(path):
    path = Path(path)
    if path.drive:
        return "//" + path.drive[0].lower() + path.as_posix()[2:]
    return "/" + path.as_posix()


def permissions(out):
    return json.loads(section(out, "JSON SNIPPET"))["permissions"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="apk-claude-")))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home, self.work, self.aux, self.pyc = (self.tmp / n for n in ("home", "work", "inputs", "pyc"))
        self.target = self.tmp / "claude_dir"
        for d in (self.home / ".claude", self.work, self.aux, self.pyc, self.target):
            d.mkdir(parents=True)
        # Fake account state; nothing may read it into output, change or remove it.
        (self.home / ".claude" / "settings.json").write_text(f'{{"fake": "{MARKER}_settings"}}\n', encoding="utf-8", newline="\n")
        (self.home / ".claude.json").write_text(f'{{"fakeAccount": "{MARKER}_account"}}\n', encoding="utf-8", newline="\n")
        (self.target / "settings.json").write_text('{"fakekeep": true}\n', encoding="utf-8", newline="\n")
        self.env = isolated_env({
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "elsewhere"), "PYTHONPYCACHEPREFIX": str(self.pyc),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
        })
        self.before_pycache = set(ROOT.joinpath("tools").rglob("__pycache__"))

    def tearDown(self):
        self.assertEqual(self.before_pycache, set(ROOT.joinpath("tools").rglob("__pycache__")))
        self.assertEqual([], list(self.pyc.rglob("*")), "bytecode must not be written")

    def cfg(self, text=None, **kw):
        path = self.aux / "agent-permission.toml"
        path.write_text(config(**kw) if text is None else text, encoding="utf-8", newline="\n")
        return path

    def run_tool(self, script, *args, cwd=None):
        proc = run_cli(script, *args, cwd=cwd or self.work, env=self.env,
                       real=getattr(self, "real_cli", False))
        return Result(proc)

    def gen(self, *flags, **kw):
        result = self.run_tool(GENERATE, "--config", self.cfg(**kw), *flags)
        self.assertEqual(0, result.rc, result)
        return result

    def perms(self, **kw):
        return permissions(self.gen(**kw).out)

    def install(self, *args, **kw):
        return self.run_tool(INSTALL, "--config", self.aux / "agent-permission.toml", *args, **kw)

    def assert_clean_failure(self, result, secret=None):
        self.assertNotEqual(0, result.rc, result)
        self.assertNotIn("Traceback", result.err, result)
        self.assertNotIn("BEGIN", result.out, "nothing may be printed on failure")
        for text in (secret, MARKER):
            if text:
                self.assertNotIn(text, result.out + result.err)


class GeneratorTest(Base):
    def test_template_mcp_examples_can_be_enabled_together(self):
        template = (ROOT / "templates" / "agent-permission.example.toml").read_text(encoding="utf-8")
        tools = {"mcp__mail__send_email", "mcp__payments__*"}
        self.assertTrue(tools.isdisjoint(self.perms(text=template)["ask"]))
        enabled = "".join(line.removeprefix("#").lstrip() if line.startswith("#") and "mcp__" in line
                          else line for line in template.splitlines(keepends=True))
        self.assertTrue(tools.issubset(self.perms(text=enabled)["ask"]))

    def test_blocks_json_shape_and_determinism(self):
        first = self.gen()
        for title in ("JSON SNIPPET", "COVERAGE REPORT"):
            self.assertIsNotNone(section(first.out, title), title)
        self.assertEqual(first.out, self.gen().out)
        data = json.loads(section(first.out, "JSON SNIPPET"))
        self.assertEqual({"permissions"}, set(data))
        self.assertEqual(set(LISTS), set(data["permissions"]))
        for key in LISTS:
            entries = data["permissions"][key]
            self.assertIsInstance(entries, list, key)
            self.assertTrue(all(isinstance(e, str) and e for e in entries), key)
            self.assertEqual(len(entries), len(set(entries)), f"{key} must have no duplicates")

    def test_ask_by_mode(self):
        for mode in ("strict", "normal"):
            perms = self.perms(mode=mode)
            self.assertIn("Bash(git push *)", perms["ask"], mode)
            self.assertIn("Bash(rm *)", perms["ask"], mode)
            self.assertEqual([], perms["deny"] + perms["allow"], mode)
        cats = {"fake_deploy": {"command_prefixes": [["fakedeploy", "--prod"]]}}
        self.assertIn("Bash(fakedeploy --prod *)", self.perms(mode="normal", cats=cats)["ask"])
        self.assertIn("Bash(fakedeploy --prod *)", self.perms(mode="strict", cats=cats)["ask"])
        full = self.perms(mode="full", cats=cats, allow={"command_prefixes": [["fakecli"]]},
                          deny={"command_prefixes": [["fakecli", "wipe"]]})
        self.assertEqual([], full["ask"], "full mode generates no ask entries")
        self.assertEqual(["Bash(fakecli *)"], full["allow"])
        self.assertEqual(["Bash(fakecli wipe *)"], full["deny"])

    def test_prefixes_become_bash_matchers(self):
        perms = self.perms(allow={"command_prefixes": [["fakecli", "status"], ["fakeone"]]},
                           deny={"command_prefixes": [["fakecli", "wipe"], ["fakeone", "--force", "x"]]})
        self.assertEqual({"Bash(fakecli status *)", "Bash(fakeone *)"}, set(perms["allow"]))
        self.assertEqual({"Bash(fakecli wipe *)", "Bash(fakeone --force x *)"}, set(perms["deny"]))

    def test_same_matcher_dedupe_prefers_deny_then_ask_then_allow(self):
        cats = {"fake_both": {"command_prefixes": [["fakeboth"], ["fakeask"]]}}
        allow = {"command_prefixes": [["fakecli"], ["fakeboth"], ["git", "push"], ["fakeask"]],
                 "paths": ["~/project/notes/**"], "domains": ["dup.example.com"]}
        deny = {"command_prefixes": [["fakecli"], ["fakeboth"], ["fakeboth"]],
                "paths": ["~/project/notes/**"], "domains": ["dup.example.com"]}
        result = self.gen(allow=allow, deny=deny, cats=cats)
        perms = permissions(result.out)
        for matcher in ("Bash(fakecli *)", "Bash(fakeboth *)", "Read(~/project/notes/**)",
                        "Edit(~/project/notes/**)", "WebFetch(domain:dup.example.com)"):
            self.assertIn(matcher, perms["deny"], matcher)
            self.assertNotIn(matcher, perms["ask"] + perms["allow"], matcher)
        self.assertIn("Bash(fakeask *)", perms["ask"])
        self.assertNotIn("Bash(fakeask *)", perms["allow"] + perms["deny"])
        self.assertIn("Bash(git push *)", perms["allow"], "an owner allow covering the built-in ask wins")
        self.assertNotIn("Bash(git push *)", perms["ask"] + perms["deny"])
        self.assertEqual(1, perms["deny"].count("Bash(fakeboth *)"))
        self.assertIn("conflict", section(result.out, "COVERAGE REPORT"))

    def test_broad_deny_is_retained_against_narrow_allow(self):
        result = self.gen("--verbose", allow={"command_prefixes": [["fakecli", "status"]], "paths": ["~/project/notes/ok/**"]},
                          deny={"command_prefixes": [["fakecli"]], "paths": ["~/project/notes/**"]})
        perms = permissions(result.out)
        self.assertIn("Bash(fakecli *)", perms["deny"])
        self.assertIn("Bash(fakecli status *)", perms["allow"])
        self.assertIn("Read(~/project/notes/**)", perms["deny"])
        self.assertIn("Read(~/project/notes/ok/**)", perms["allow"])
        report = section(result.out, "COVERAGE REPORT").lower()
        self.assertIn("precedence", report, "the report must defer to Claude Code's own precedence")

    def test_paths_become_read_and_edit_but_never_write(self):
        cats = {"fake_site": {"paths": ["docs/site/**"]}}
        perms = self.perms(workspaces=["~/project"], allow={"paths": ["~/project/notes/**"]},
                           deny={"paths": ["docs/**"]}, cats=cats)
        self.assertIn("Read(~/project/notes/**)", perms["allow"])
        self.assertIn("Edit(~/project/notes/**)", perms["allow"])
        self.assertIn("Read(~/project/docs/**)", perms["deny"])
        self.assertIn("Edit(~/project/docs/**)", perms["deny"])
        self.assertIn("Read(~/project/docs/site/**)", perms["ask"])
        self.assertIn("Edit(~/project/docs/site/**)", perms["ask"])
        every = [e for key in LISTS for e in perms[key]]
        self.assertEqual([], [e for e in every if e.startswith("Write(")], "Write(path) is never generated")

    def test_domains_are_scoped_to_webfetch(self):
        cats = {"fake_site": {"domains": ["site.example.com"]}}
        perms = self.perms(domains=["Allowed.Example.com"], allow={"domains": ["Allowed.Example.com"]},
                           deny={"domains": ["blocked.example.com"]}, cats=cats)
        self.assertIn("WebFetch(domain:allowed.example.com)", perms["allow"])
        self.assertIn("WebFetch(domain:blocked.example.com)", perms["deny"])
        self.assertIn("WebFetch(domain:site.example.com)", perms["ask"])
        every = [e for key in LISTS for e in perms[key]]
        self.assertEqual([], [e for e in every if "example.com" in e and not e.startswith("WebFetch(domain:")])
        self.assertNotIn("WebFetch", every, "no unscoped WebFetch entry")

    def test_mcp_names_are_bare_exact_and_canonical_only(self):
        good = "mcp__fake_server__fake_tool"
        bad = ["mcp__fake_server__tool(arg)", "mcp__fake_server__a b", "mcp__Fake Server__tool", "mcp__only"]
        # A syntactically valid exact custom name is emitted as written, with a spelling reminder.
        result = self.gen(allow={"tools": [good]}, deny={"tools": bad + ["FakeTool"]},
                          cats={"fake_mcp": {"tools": ["mcp__other__send"]}})
        perms = permissions(result.out)
        self.assertIn(good, perms["allow"])
        self.assertIn("mcp__other__send", perms["ask"])
        every = [e for key in LISTS for e in perms[key]]
        for name in bad:
            self.assertNotIn(name, every, name)
        self.assertEqual(["FakeTool"], perms["deny"], "no invalid tool may become a deny entry")
        report = section(result.out, "COVERAGE REPORT")
        for index in range(len(bad)):
            self.assertRegex(report, rf"always_deny\.tools\[{index}\]: .*omitted")
        self.assertRegex(report, r"always_deny\.tools\[3\]: bare server-level MCP name: .*not widened.*mcp__server__\*")
        self.assertNotRegex(report, r"it would cover every tool")
        self.assertRegex(report, r"WARNING: tool spelling: always_deny\.tools\[4\]")

    def test_control_characters_fail_and_unsafe_bash_tokens_are_omitted_without_raw_values(self):
        for bad in ("\x01", "\x7f", "\x85"):
            result = self.run_tool(GENERATE, "--config", self.cfg(deny={"command_prefixes": [["fakeecho", "a" + bad]]}))
            self.assert_clean_failure(result)
        unsafe = ["naïve ☃", "q\"s", "a;b", "a b", "$HOME", "a*", "a'b", "~x", "a\\b", "a|b", "a\tb", "a\nb"]
        prefixes = [["fakeecho", token] for token in unsafe] + [["fakeok", "--flag=1"]]
        result = self.gen(deny={"command_prefixes": prefixes})
        self.assertEqual(["Bash(fakeok --flag=1 *)"], permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        for index in range(len(unsafe)):
            self.assertRegex(report, rf"always_deny\.command_prefixes\[{index}\]")
        self.assertNotIn("fakeecho", result.out + result.err)

    def test_path_selector_rules_reject_unsafe_forms_without_widening(self):
        # Spaces, common Unicode and deny wildcards are anchored per root (R0 rework items 1 and 2).
        good = ["~/project/notes/**", "/fake/abs/**", "src/*.py", "fake dir/**", "naïve/**", "**", "*", "~/**", "/**",
                "**/*"]
        bad = ["!docs/**", "../x/**", "./docs/**", "docs/../x", "~other/x", "//xx/y",
               "docs/", "C:fake", "docs/[a]*", "docs/*.{py,md}", "a**b/x"]
        result = self.gen(workspaces=["~/project", "/fake/root"], deny={"paths": good + bad})
        deny = permissions(result.out)["deny"]
        rooted = [f"{a}/{p}" for p in ("src/*.py", "fake dir/**", "naïve/**", "**", "*", "**/*")
                  for a in ("~/project", "//fake/root")]
        self.assertEqual(
            sorted(f"{tool}({p})" for tool in ("Read", "Edit") for p in (
                "~/project/notes/**", "//fake/abs/**", "~/**", "//**", *rooted)), deny)
        report = section(result.out, "COVERAGE REPORT")
        for index in range(len(good), len(good) + len(bad)):
            self.assertRegex(report, rf"always_deny\.paths\[{index}\]")
        self.assertEqual([], [e for e in deny if e.startswith("Write(") or "(*)" in e or "(**)" in e])

    def test_unsupported_roots_do_not_anchor_relative_selectors(self):
        # Spaced home and relative roots anchor (R0 rework item 1); a root with a rule-breaking character does not.
        result = self.gen(workspaces=["/fake/a(b)", "~/fake dir", "rel dir"], deny={"paths": ["docs/**", "~/fixed/**"]})
        rel = edit_anchor(self.aux / "rel dir")
        self.assertEqual(sorted(f"{tool}({p})" for tool in ("Read", "Edit") for p in (
            "~/fixed/**", "~/fake dir/docs/**", f"{rel}/docs/**")), permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        self.assertRegex(report, r"workspaces\[0\]: root form cannot be anchored")
        self.assertNotRegex(report, r"workspaces\[[12]\]: root form cannot be anchored")
        self.assertNotRegex(report, r"always_deny\.paths\[0\]")

    def test_report_gaps_and_advisory_categories(self):
        cats = {"fake_site": {"paths": ["site/**"], "tools": ["FakeTool"]}}
        result = self.gen("--verbose", allow={"tools": ["FakeAllow"], "command_prefixes": [["fakecli"]]},
                          deny={"categories": ["payment"]}, cats=cats)
        report = section(result.out, "COVERAGE REPORT")
        self.assertRegex(report, r"always_allow\.tools\[0\]")
        self.assertRegex(report, r"always_deny\.categories\[0\]")
        self.assertRegex(report, r"dangerous_categories\[custom entry \d+\]\.matchers\.tools\[0\]")
        for cid in ("external_message", "payment"):
            self.assertRegex(report, rf"category {cid}: .*not enforced")
        # Valid exact custom tool names are emitted as written; the report and stderr still never echo them.
        perms = permissions(result.out)
        self.assertEqual((["FakeAllow"], ["FakeTool"]), ([e for e in perms["allow"] if e.startswith("Fake")],
                                                         [e for e in perms["ask"] if e.startswith("Fake")]))
        self.assertNotIn("fake_site", result.out + result.err, "custom IDs are never echoed")
        for raw in ("FakeTool", "FakeAllow"):
            self.assertNotIn(raw, report + result.err, "raw values are never echoed in the report")
        lowered = report.lower()
        for topic in ("double confirmation", "temp_file_patterns", "learning", "approval_timeout_seconds", "sandbox",
                      "dontask", "read(*)", "pending", "report-only", "precedence"):
            self.assertIn(topic, lowered, topic)
        self.assertIn("entire native tool call", report, "allow entries carry the per-call warning")
        self.assertIn("entire native tool call", result.err)

    def test_learned_rules_are_reported_by_index_and_never_emitted(self):
        tail = (learned("fakelearn-future") + learned("fakelearn-past", "2001-01-01T00:00:00Z", 'match = "prefix"\n')
                + learned("fakelearn-naive", "2999-12-31T23:59:59") + learned("fakelearn-quoted", f'"{FUTURE}"')
                + '[[learned_rules]]\nargv = ["fakelearn-missing"]\n')
        result = self.gen(tail=tail)
        everything = result.out + result.err
        for raw in ("fakelearn", "2999", "2001-01-01", "expires ="):
            self.assertNotIn(raw, everything)
        perms = permissions(result.out)
        self.assertEqual([], [e for key in LISTS for e in perms[key] if "learn" in e.lower()])
        lines = [l for l in section(result.out, "COVERAGE REPORT").splitlines() if l.startswith("learned_rules[")]
        self.assertEqual(5, len(lines))
        for index, word in enumerate(("report-only", "expired", "invalid", "invalid", "invalid")):
            self.assertIn(f"learned_rules[{index}]", lines[index])
            self.assertIn(word, lines[index])

    def test_invalid_input_is_sanitized(self):
        good = config()
        cases = {
            "syntax": 'mode = "normal\nsecret_marker_value = 1\n', "empty": "", "mode": config(mode="yolo"),
            "duplicate": "secret_marker_key = 1\nsecret_marker_key = 2\n" + good,
            "mode type": good.replace('"normal"', "3", 1),
            "builtin unknown field": good.replace("[dangerous_categories.payment]\n", "[dangerous_categories.payment]\nsecret_marker = 1\n"),
            "empty argv": config(deny={"command_prefixes": [[]]}),
            "flat prefix": config(deny={"command_prefixes": ["secret_marker"]}),
            "argv type": config(deny={"command_prefixes": [["fakecli", 1]]}),
            "paths not array": good.replace("paths = []", 'paths = "secret_marker"', 1),
            "domains not array": good.replace("domains = []", "domains = 5", 1),
            "path entry type": config(deny={"paths": [3]}),
            "unknown field": good.replace("[always_deny]\n", "[always_deny]\nsecret_marker = []\n"),
            "custom no matcher": config(cats={"fake_custom": {}}),
            "workspace dots": config(workspaces=["/fake/../x"]), "workspace relative dots": config(workspaces=["secret_marker/../x"]),
            "wildcard host": config(domains=["*.example.com"]),
            "host url": config(allow={"domains": ["https://sub.example.com/x"]}),
            "not utf8": None,
        }
        for label, text in cases.items():
            with self.subTest(label):
                path = self.cfg(text or "")
                if text is None:
                    path.write_bytes(b"\xff\xfe\x00")
                self.assert_clean_failure(self.run_tool(GENERATE, "--config", path), secret="secret_marker")
        self.assert_clean_failure(self.run_tool(GENERATE, "--config", self.aux / "absent.toml"))
        self.assert_clean_failure(self.run_tool(GENERATE))

    def test_config_defaults_to_work_directory_file(self):
        self.real_cli = True
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8", newline="\n")
        result = self.run_tool(GENERATE)
        self.assertEqual(0, result.rc, result)
        self.assertIn("Bash(fakedefault *)", permissions(result.out)["deny"])

    def test_config_that_names_settings_or_account_files_is_refused_before_opening(self):
        valid = config(deny={"command_prefixes": [[MARKER]]})
        for rel in (".claude/settings.json", ".claude/settings.local.json", ".claude.json", ".claude/.credentials.json"):
            holder = self.tmp / ("cfg_" + re.sub(r"\W", "_", rel))
            path = holder / rel
            path.parent.mkdir(parents=True)
            path.write_text(valid, encoding="utf-8", newline="\n")
            fifo = holder / "fifo" / rel
            fifo.parent.mkdir(parents=True)
            if os.name == "posix":
                os.mkfifo(fifo)  # opening it would block forever; refusal must come first
            else:
                fifo = None
            for candidate in (path, fifo):
                if candidate is None:
                    continue
                for script, extra in ((GENERATE, ()), (INSTALL, ("--target-dir", self.target, "--apply"))):
                    with self.subTest(rel=rel, script=script.name, fifo=candidate == fifo):
                        before = tree(self.target)
                        proc = subprocess.run([sys.executable, "-B", str(script), "--config", str(candidate), *map(str, extra)],
                                              cwd=str(self.work), env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
                        result = Result(proc)
                        self.assert_clean_failure(result, secret=MARKER)
                        self.assertEqual(before, tree(self.target))
        link = self.aux / "agent-permission.toml"
        symlink(link, self.home / ".claude" / "settings.json")
        self.assert_clean_failure(self.run_tool(GENERATE, "--config", link))

    def test_config_path_traversal_is_rejected(self):
        (self.aux / "foo").mkdir()
        (self.aux / "config.toml").write_text(config(), encoding="utf-8", newline="\n")
        ambiguous = f"{self.aux}/foo/../config.toml"
        self.assert_clean_failure(self.run_tool(GENERATE, "--config", ambiguous))
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            result = self.run_tool(INSTALL, "--config", ambiguous, "--target-dir", self.target, *flags)
            self.assert_clean_failure(result)
        self.assertEqual(before, tree(self.tmp))

    def test_real_claude_directory_is_not_read(self):
        result = self.gen()
        self.assertNotIn(MARKER, result.out + result.err)
        self.assertEqual({".claude/settings.json", ".claude.json"} <= set(tree(self.home)), True)


class R0ReworkTest(Base):
    """R0 rework items 1 and 2: legal paths, deny wildcards, Bash tokens and tool names are not silently dropped."""

    @staticmethod
    def entries(*patterns):
        return sorted(f"{tool}({p})" for tool in ("Read", "Edit") for p in patterns)

    def test_relative_roots_anchor_under_config_parents_with_spaces_and_unicode(self):
        base = self.tmp / "cfg dir ünï 目录"
        base.mkdir()
        path = base / "agent-permission.toml"
        path.write_text(config(workspaces=["proj", "sub dir/naïve"], deny={"paths": ["docs/**"]}), encoding="utf-8", newline="\n")
        result = self.run_tool(GENERATE, "--config", path)
        self.assertEqual(0, result.rc, result)
        anchors = [edit_anchor(base / rel) for rel in ("proj", "sub dir/naïve")]
        self.assertEqual(self.entries(*(f"{a}/docs/**" for a in anchors)), permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        self.assertNotRegex(report, r"workspaces\[\d\]: root form cannot be anchored")
        self.assertNotRegex(report, r"always_deny\.paths\[0\]")

    def test_absolute_home_roots_and_paths_accept_spaces_and_unicode(self):
        result = self.gen(workspaces=["~/fake dir", "/fake/Ünïcode 目录"],
                          deny={"paths": ["notes/**", "~/My Notes/*.md", "/fake/abs dir/文件.txt"]})
        self.assertEqual(self.entries("~/fake dir/notes/**", "//fake/Ünïcode 目录/notes/**", "~/My Notes/*.md",
                                      "//fake/abs dir/文件.txt"), permissions(result.out)["deny"])
        # Only gap lines count; advisory prose may say "not translated" about other features.
        report = section(result.out, "COVERAGE REPORT")
        self.assertEqual([], [l for l in report.splitlines() if l.startswith("not translated")], report)

    def test_rule_breaking_glob_and_control_characters_stay_rejected(self):
        roots = ["~/project", "/fake/[x]", "/fake/a*b", "~/fake(x)", "/fake/a)b", "/fake/a\u202eb", "/fake/a?b",
                 "/fake/{a}", "/fake/ xlead"]
        paths = ["docs/a(b)/**", "docs/a)b", "docs/x\u202e/**", "docs/a\x01b/**", "docs/a\x85b", "docs/a?b",
                 "docs/{a}", "docs/a:b", "docs/ xlead/**", "~/a\"b", "docs/\u2028x"]
        result = self.gen(workspaces=roots, deny={"paths": paths + ["ok/**"]})
        self.assertEqual(self.entries("~/project/ok/**"), permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        for i in range(1, len(roots)):
            self.assertRegex(report, rf"workspaces\[{i}\]: root form cannot be anchored")
        for i in range(len(paths)):
            self.assertRegex(report, rf"always_deny\.paths\[{i}\]: ")
        for raw in ("fake(x)", "a)b", "\u202e", "\x01", "\x85", "\u2028", "xlead"):
            self.assertNotIn(raw, result.out + result.err)

    def test_deny_wildcards_are_anchored_to_each_workspace(self):
        result = self.gen(workspaces=["~/project", "/fake/root"], deny={"paths": ["**", "*.pem", "**/*.key"]})
        self.assertEqual(self.entries(*(f"{a}/{p}" for a in ("~/project", "//fake/root")
                                        for p in ("**", "*.pem", "**/*.key"))), permissions(result.out)["deny"])
        self.assertNotRegex(section(result.out, "COVERAGE REPORT"), r"always_deny\.paths")

    def test_explicitly_anchored_whole_trees_are_honored_and_allow_carries_a_reminder(self):
        result = self.gen(deny={"paths": ["~/**", "/**"]}, allow={"paths": ["**", "~/**"]})
        perms = permissions(result.out)
        self.assertEqual(self.entries("~/**", "//**"), perms["deny"])
        self.assertEqual(self.entries("~/project/**"), perms["allow"], "~/** resolves to deny, which wins")
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if "whole-tree path selectors" in l]
        self.assertEqual(1, len(lines), report)
        self.assertIn("always_allow.paths[0]", lines[0])
        self.assertNotIn("always_allow.paths[1]", lines[0], "its entries end up denied, so no allow warning")
        self.assertNotIn("always_deny", lines[0])

    def test_wildcards_never_fall_back_to_unanchored_entries(self):
        result = self.gen(workspaces=["/fake/a(b)"], deny={"paths": ["**", "*.pem", "**/*.key"]})
        perms = permissions(result.out)
        self.assertEqual([], perms["deny"])
        report = section(result.out, "COVERAGE REPORT")
        for i in range(3):
            self.assertRegex(report, rf"always_deny\.paths\[{i}\]: no supported workspace root")

    def test_windows_drive_roots_and_paths_anchor_in_posix_form(self):
        # Official docs: Windows paths are matched in POSIX form (drive C: becomes /c, written //c in a rule).
        result = self.gen(workspaces=["C:\\fake dir\\proj", "D:/data", "E:\\"],
                          deny={"paths": ["docs/**", "C:\\fake\\secrets\\*.pem", "d:/x y/**"]})
        self.assertEqual(self.entries("//c/fake dir/proj/docs/**", "//d/data/docs/**", "//e/docs/**",
                                      "//c/fake/secrets/*.pem", "//d/x y/**"), permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        self.assertNotRegex(report, r"workspaces\[\d\]: root form cannot be anchored")
        self.assertEqual([], [l for l in report.splitlines() if l.startswith("not translated")], report)

    def test_windows_ads_traversal_and_bare_drive_stay_rejected(self):
        # Unsafe roots (.., ADS) already fail the whole run; selectors are omitted and reported.
        result = self.gen(workspaces=["C:\\ok"],
                          deny={"paths": ["C:\\a\\..\\x", "C:\\f:s", "C:x", "C:\\ok\\a*b**"]})
        self.assertEqual([], permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        for i in range(4):
            self.assertRegex(report, rf"always_deny\.paths\[{i}\]: ")

    def test_whole_server_mcp_is_only_emitted_when_written_explicitly(self):
        result = self.gen(allow={"tools": ["mcp__fake_srv__*", "mcp__other__tool"]},
                          deny={"tools": ["mcp__bad_srv__*", "mcp__bare"]})
        perms = permissions(result.out)
        self.assertEqual(["mcp__bad_srv__*"], perms["deny"])
        self.assertEqual(["mcp__fake_srv__*", "mcp__other__tool"], perms["allow"])
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if "MCP wildcard rules" in l]
        self.assertEqual(1, len(lines), report)
        self.assertIn("always_allow.tools[0]", lines[0])
        self.assertNotIn("always_deny", lines[0], "a deny needs no allow warning")
        self.assertRegex(report, r"always_deny\.tools\[1\]: bare server-level MCP name")
        self.assertNotRegex(report, r"tool spelling: always_allow\.tools\[0\]")

    def test_whole_tree_reminder_is_one_line_and_skips_selectors_that_end_up_denied(self):
        result = self.gen(allow={"paths": ["**", "/**"]}, deny={"paths": ["**"]})
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if "whole-tree path selectors" in l]
        self.assertEqual(1, len(lines), report)
        self.assertIn("always_allow.paths[1]", lines[0])
        self.assertNotIn("always_allow.paths[0]", lines[0], "its entries end up denied")

    def test_literal_drive_anchors_are_accepted_and_merge_with_windows_forms(self):
        # The documented //c/... form is the same key as C:\\... ; a longer first component is not a drive.
        result = self.gen(workspaces=["//c/work", "C:\\work", "//D"],
                          deny={"paths": ["docs/**", "//c/work/secrets/*.pem", "//e/x y/**", "//cc/x/**", "//c"]})
        self.assertEqual(self.entries("//c/work/docs/**", "//d/docs/**", "//c/work/secrets/*.pem", "//e/x y/**"),
                         permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        self.assertNotRegex(report, r"workspaces\[\d\]: root form cannot be anchored")
        self.assertRegex(report, r"always_deny\.paths\[3\]: ambiguous anchor")
        self.assertRegex(report, r"always_deny\.paths\[4\]: ")

    def test_mcp_wildcards_and_server_names_with_double_underscores(self):
        result = self.gen(
            allow={"tools": ["mcp__reports__v2__*", "mcp__github__get_*", "mcp__reports__v2__run",
                             "mcp__*", "mcp__*__x", "mcp__a__b(arg)", "mcp__a__b*c", "mcp__a_*", "*"]})
        self.assertEqual(["mcp__github__get_*", "mcp__reports__v2__*", "mcp__reports__v2__run"],
                         permissions(result.out)["allow"])
        report = section(result.out, "COVERAGE REPORT")
        for i in range(3, 9):
            self.assertRegex(report, rf"always_allow\.tools\[{i}\]: ")

    def test_deny_and_ask_accept_tool_name_globs_but_not_parentheses(self):
        # Official docs: deny and ask rules take a glob in the tool-name position, e.g. "mcp__*" denies every MCP tool.
        result = self.gen(deny={"tools": ["mcp__*", "mcp__*__x", "*_suffix", "mcp__a__b(arg)", "mcp__x(*)"]},
                          cats={"fake_mcp": {"tools": ["mcp__other__*"]}})
        perms = permissions(result.out)
        self.assertEqual(["*_suffix", "mcp__*", "mcp__*__x"], perms["deny"])
        self.assertIn("mcp__other__*", perms["ask"])
        report = section(result.out, "COVERAGE REPORT")
        for i in (3, 4):
            self.assertRegex(report, rf"always_deny\.tools\[{i}\]: ")
        self.assertNotRegex(report, r"always_deny\.tools\[[012]\]: ")
        self.assertEqual([], [l for l in report.splitlines() if "broad allow" in l], "a deny needs no allow reminder")

    def test_all_broad_allow_reminders_are_one_line(self):
        result = self.gen(allow={"paths": ["**"], "tools": ["mcp__fake_srv__*", "mcp__fake_srv__get_*"]})
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if "broad allow rules" in l]
        self.assertEqual(1, len(lines), report)
        self.assertIn("always_allow.paths[0]", lines[0])
        self.assertIn("always_allow.tools[0]", lines[0])
        self.assertIn("always_allow.tools[1]", lines[0])
        self.assertEqual([], [l for l in report.splitlines() if l.startswith("WARNING:") and "whole-tree" in l and "broad allow" not in l])

    def test_bash_tokens_with_colon_at_and_plus_are_emitted(self):
        perms = self.perms(allow={"command_prefixes": [["npm", "run", "test:unit"], ["fakepkg", "add", "pkg@1.0"]]},
                           deny={"command_prefixes": [["g++", "-O2"], ["fakessh", "user@host:path"],
                                                      ["fakeecho", "a(b"], ["fakeecho", "a)b"], ["fakeecho", "a:*"]]})
        self.assertEqual(["Bash(fakepkg add pkg@1.0 *)", "Bash(npm run test:unit *)"], perms["allow"])
        self.assertEqual(["Bash(fakessh user@host:path *)", "Bash(g++ -O2 *)"], perms["deny"])

    def test_more_builtin_tool_names_are_emitted_and_typos_get_a_suggestion(self):
        result = self.gen(allow={"tools": ["Glob", "Grep"]}, deny={"tools": ["NotebookEdit", "Agent", "Grepp"]})
        perms = permissions(result.out)
        self.assertEqual(["Glob", "Grep"], perms["allow"])
        self.assertEqual(["Agent", "Grepp", "NotebookEdit"], perms["deny"], "a valid exact custom name is emitted")
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if "always_deny.tools[2]" in l]
        self.assertEqual(1, len(lines))
        self.assertIn("did you mean Grep", lines[0])
        self.assertEqual(1, sum(l.startswith("WARNING: tool spelling:") for l in report.splitlines()))
        self.assertNotRegex(report, r"always_deny\.tools\[[01]\]|always_allow\.tools")

    def test_custom_tool_names_share_one_reminder_and_invalid_names_stay_omitted(self):
        result = self.gen(allow={"tools": ["FakeAllow"]}, deny={"tools": ["Grepp", "Fake Tool", "Fake(x)", "Fake*"]},
                          cats={"fake_tools": {"tools": ["FakeTool"]}})
        perms = permissions(result.out)
        # The default fixture keeps the built-in delete and push categories, so their asks are expected too.
        builtin_asks = [G.bash_entry(a) for prefixes in G.GC.BUILTIN_PREFIXES.values() for a in prefixes]
        self.assertEqual((["FakeAllow"], ["Fake*", "Grepp"], sorted([*builtin_asks, "FakeTool"])),
                         (perms["allow"], perms["deny"], perms["ask"]))
        report = section(result.out, "COVERAGE REPORT")
        lines = [l for l in report.splitlines() if l.startswith("WARNING: tool spelling:")]
        self.assertEqual(1, len(lines), report)
        for where in ("always_allow.tools[0]", "always_deny.tools[0] (did you mean Grep?)",
                      "dangerous_categories[custom entry 4].matchers.tools[0]"):
            self.assertIn(where, lines[0])
        for i in (1, 2):
            self.assertRegex(report, rf"always_deny\.tools\[{i}\]: not a valid exact tool name")
            self.assertNotIn(f"always_deny.tools[{i}]", lines[0])
        # A deny glob is emitted as written (official docs) and is not a spelling candidate.
        self.assertNotIn("always_deny.tools[3]", lines[0])


class SandboxScopeReportTest(Base):
    """One consolidated report line flags final scoped allow entries that may widen sandbox access."""

    PREFIX = "WARNING: sandbox scope:"
    NETWORK = "may expand network access"
    WRITE = "may expand file write access"
    HOST = "fetch.example.com"
    PATH = "~/project/notes/**"

    def scope(self, *flags, **kw):
        result = self.gen(*flags, **kw)
        report = section(result.out, "COVERAGE REPORT")
        return permissions(result.out), report, [l for l in report.splitlines() if l.startswith(self.PREFIX)]

    def assert_scope_line(self, effects, **kw):
        perms, report, lines = self.scope(**kw)
        self.assertEqual(1, len(lines), report)
        self.assertIn("with the sandbox enabled", lines[0])
        for effect in (self.NETWORK, self.WRITE):
            if effect in effects:
                self.assertIn(effect, lines[0], effect)
            else:
                self.assertNotIn(effect, report, f"{effect} is said only when that type is present")
        for raw in (self.HOST, "notes", "example.com"):
            self.assertNotIn(raw, lines[0], "raw values are never echoed")
        return perms

    def test_webfetch_domain_allow_only_may_expand_network_access(self):
        perms = self.assert_scope_line({self.NETWORK}, allow={"domains": [self.HOST]})
        self.assertEqual([f"WebFetch(domain:{self.HOST})"], perms["allow"])

    def test_edit_path_allow_only_may_expand_file_write_access(self):
        perms = self.assert_scope_line({self.WRITE}, allow={"paths": [self.PATH]})
        self.assertIn(f"Edit({self.PATH})", perms["allow"])
        self.assertEqual([], [e for e in perms["allow"] if e.startswith("WebFetch")])

    def test_both_types_and_multiple_entries_share_one_consolidated_line(self):
        hosts, paths = [self.HOST, "other.example.com"], [self.PATH, "docs/**"]
        cases = {
            "multiple domains": ({self.NETWORK}, {"domains": hosts}),
            "multiple paths": ({self.WRITE}, {"paths": paths}),
            "both": ({self.NETWORK, self.WRITE}, {"domains": [self.HOST], "paths": [self.PATH]}),
            "both, multiple": ({self.NETWORK, self.WRITE}, {"domains": hosts, "paths": paths}),
        }
        for label, (effects, allow) in cases.items():
            with self.subTest(label):
                self.assert_scope_line(effects, allow=allow)

    def test_no_line_without_a_final_scoped_allow(self):
        scoped = {"domains": [self.HOST], "paths": [self.PATH]}
        # label: (config, exact final allow array, list that must hold the scoped entries)
        cases = {
            "default": ({}, [], None),
            "deny only": ({"deny": scoped}, [], "deny"),
            "ask only": ({"cats": {"fake_site": scoped}}, [], "ask"),
            "bare WebFetch allow": ({"allow": {"tools": ["WebFetch"]}}, ["WebFetch"], None),
            "identical allow resolved to deny": ({"allow": scoped, "deny": scoped}, [], "deny"),
            "identical allow resolved to ask": ({"allow": scoped, "cats": {"fake_site": scoped}}, [], "ask"),
        }
        for label, (kw, allow, holder) in cases.items():
            with self.subTest(label):
                perms, report, lines = self.scope(**kw)
                self.assertEqual([], lines, report)
                for effect in (self.NETWORK, self.WRITE):
                    self.assertNotIn(effect, report, effect)
                self.assertEqual(allow, perms["allow"])
                if holder:
                    self.assertIn(f"WebFetch(domain:{self.HOST})", perms[holder])
                    self.assertIn(f"Edit({self.PATH})", perms[holder])

    def test_blanket_subprocess_wording_is_gone_and_runtime_stays_pending(self):
        for kw in ({}, {"allow": {"domains": [self.HOST], "paths": [self.PATH]}}):
            with self.subTest(allow=bool(kw)):
                _, report, _ = self.scope("--verbose", **kw)
                self.assertNotIn("arbitrary subprocesses", report)
                self.assertNotRegex(report, r"Read and Edit entries do not constrain")
                self.assertNotIn("WebFetch entries do not cover network commands run through Bash", report)
                self.assertIn("pending", report.lower())


class InstallerTest(Base):
    def apply(self, target=None, **kw):
        self.cfg(**kw)
        return self.install("--target-dir", target or self.target, "--apply")

    def test_preview_is_default_and_writes_nothing(self):
        self.cfg(deny={"command_prefixes": [["fakecli", "wipe"]]})
        missing = self.tmp / "not" / "yet" / ".claude"
        before = tree(self.tmp)
        for target in (self.target, missing):
            result = self.install("--target-dir", target)
            self.assertEqual(0, result.rc, result)
            self.assertIn("PREVIEW", result.out)
            self.assertIn(json.dumps(str(Path(target) / SETTINGS_NAME))[1:-1], result.out)
            for title in ("JSON SNIPPET", "COVERAGE REPORT"):
                self.assertIsNotNone(section(result.out, title))
            self.assertIn("Bash(fakecli wipe *)", permissions(result.out)["deny"])
        self.assertEqual(before, tree(self.tmp))

    def test_apply_writes_only_the_generated_file_with_verified_readback(self):
        generated = section(self.gen().out, "JSON SNIPPET")
        before = tree(self.tmp)
        result = self.apply()
        self.assertEqual(0, result.rc, result)
        self.assertIn("verified: byte-for-byte readback matches", result.out)
        after = tree(self.tmp)
        self.assertEqual({f"claude_dir/{SETTINGS_NAME}"}, set(after) - set(before))
        self.assertEqual(generated.encode(), after[f"claude_dir/{SETTINGS_NAME}"])
        self.assertEqual(before, {k: after[k] for k in before}, "settings.json and account state stay byte-identical")
        self.assertEqual(f'{{"fakeAccount": "{MARKER}_account"}}\n', (self.home / ".claude.json").read_text(encoding="utf-8"))
        self.assertNotIn(MARKER, result.out + result.err)

    def test_apply_creates_missing_directories(self):
        result = self.apply(self.tmp / "new" / "deeper")
        self.assertEqual(0, result.rc, result)
        self.assertTrue((self.tmp / "new" / "deeper" / SETTINGS_NAME).is_file())

    def test_overwrite_backs_up_differing_bytes_and_unchanged_is_noop(self):
        (self.target / SETTINGS_NAME).write_text("# previous fake\n", encoding="utf-8", newline="\n")
        first = self.apply(deny={"command_prefixes": [["fakecli", "one"]]})
        self.assertEqual(0, first.rc, first)
        backups = [n for n in os.listdir(self.target) if n.endswith(".bak")]
        self.assertEqual(1, len(backups), backups)
        self.assertRegex(backups[0], re.escape(SETTINGS_NAME) + r"\.\d{8}T\d{12}Z(-\d+)?\.bak$")
        self.assertEqual("# previous fake\n", (self.target / backups[0]).read_text(encoding="utf-8"))
        self.assertNotIn("previous fake", first.out + first.err, "old bytes are never printed")
        self.assertEqual('{"fakekeep": true}\n', (self.target / "settings.json").read_text(encoding="utf-8"))
        before = tree(self.tmp)
        again = self.install("--target-dir", self.target, "--apply")
        self.assertEqual(0, again.rc, again)
        self.assertIn("no-op", again.out)
        self.assertEqual(before, tree(self.tmp), "an unchanged file needs no backup and no write")
        self.assertEqual(0, self.apply(deny={"command_prefixes": [["fakecli", "two"]]}).rc)
        self.assertEqual(2, len([n for n in os.listdir(self.target) if n.endswith(".bak")]))

    def test_binary_old_bytes_are_backed_up_exactly_and_never_printed(self):
        old = b"\xff\xfe\x00" + MARKER.encode() + b"_old\x00\x80\r\n"
        (self.target / SETTINGS_NAME).write_bytes(old)
        self.cfg()
        preview = self.install("--target-dir", self.target)
        self.assertEqual(0, preview.rc, preview)
        self.assertNotIn(MARKER, preview.out + preview.err)
        result = self.install("--target-dir", self.target, "--apply")
        self.assertEqual(0, result.rc, result)
        self.assertNotIn(MARKER, result.out + result.err)
        backups = [n for n in os.listdir(self.target) if n.endswith(".bak")]
        self.assertEqual(1, len(backups))
        self.assertEqual(old, (self.target / backups[0]).read_bytes())
        self.assertEqual(section(self.gen().out, "JSON SNIPPET").encode(), (self.target / SETTINGS_NAME).read_bytes())

    def test_readback_mismatch_fails_and_never_claims_success(self):
        self.cfg()
        for existing in (None, "# keep me\n"):
            if existing:
                (self.target / SETTINGS_NAME).write_text(existing, encoding="utf-8", newline="\n")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(I, "readback", return_value=b"tampered"):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = I.main(["--config", str(self.aux / "agent-permission.toml"), "--target-dir", str(self.target), "--apply"])
            self.assertEqual(1, rc)
            self.assertNotIn("verified", out.getvalue())
            self.assertRegex(err.getvalue(), r"FAILED|failed")
        self.assertEqual("# keep me\n", (self.target / SETTINGS_NAME).read_text(encoding="utf-8"), "a failed backup must leave the target alone")

    def test_config_defaults_to_work_directory_file(self):
        self.real_cli = True
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            self.assert_clean_failure(self.run_tool(INSTALL, "--target-dir", self.target, *flags))
        self.assertEqual(before, tree(self.tmp), "an absent default config must write nothing")
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8", newline="\n")
        applied = self.run_tool(INSTALL, "--target-dir", self.target, "--apply")
        self.assertEqual(0, applied.rc, applied)
        self.assertIn("Bash(fakedefault *)", (self.target / SETTINGS_NAME).read_text(encoding="utf-8"))

    def test_invalid_config_apply_writes_nothing(self):
        self.cfg('mode = "yolo"\n')
        before = tree(self.tmp)
        self.assert_clean_failure(self.install("--target-dir", self.target, "--apply"))
        self.assertEqual(before, tree(self.tmp))

    def test_oversized_fragment_is_refused_before_any_write(self):
        self.cfg()
        missing = self.tmp / "not" / "yet" / ".claude"
        before = tree(self.tmp)
        for target in (self.target, missing):
            for flags in ((), ("--apply",)):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(I.IC, "MAX_RULES", 16):
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        rc = I.main(["--config", str(self.aux / "agent-permission.toml"), "--target-dir", str(target), *flags])
                self.assertEqual(1, rc)
                self.assertIn("too large", err.getvalue())
                self.assertEqual("", out.getvalue())
                self.assertEqual(before, tree(self.tmp), "nothing may be created, backed up or replaced")

    def test_next_steps_name_owner_apply_settings_file_and_arrays(self):
        self.cfg()
        text = self.install("--target-dir", self.target).out
        for phrase in ("--apply is off by default", "settings.json", "permissions.allow", "permissions.ask", "permissions.deny"):
            self.assertIn(phrase, text)

    def test_unsafe_targets_are_refused_without_disclosure(self):
        self.cfg()
        real = self.tmp / "real_parent"
        (real / ".claude").mkdir(parents=True)
        victim = self.aux / "victim.txt"
        victim.write_text("do not touch\n", encoding="utf-8", newline="\n")
        secret = self.aux / "secret_marker.txt"
        secret.write_text("secret_marker_content\n", encoding="utf-8", newline="\n")
        hard = self.tmp / "hard"
        hard.mkdir()
        os.link(secret, hard / SETTINGS_NAME)
        cases = [hard, victim, self.tmp / "a" / ".." / "claude_dir"]
        fifo = self.tmp / "fifo"
        if os.name == "posix":
            fifo.mkdir()
            os.mkfifo(fifo / SETTINGS_NAME)
            cases.append(fifo)
        with self.subTest(kind="symlink"):
            symlink(self.tmp / "link_parent", real, target_is_directory=True)
            symlink(self.tmp / "link_dir", real, target_is_directory=True)
            symlink(self.target / SETTINGS_NAME, victim)
            cases.extend([self.tmp / "link_dir", self.tmp / "link_parent" / ".claude", self.target])
        for target in cases:
            self.real_cli = target == fifo  # keep a process timeout for a blocking open
            for flags in ((), ("--apply",)):
                with self.subTest(target=target.name, flags=flags):
                    before = tree(self.tmp)
                    result = self.install("--target-dir", target, *flags)
                    self.assert_clean_failure(result, secret="secret_marker_content")
                    self.assertEqual(before, tree(self.tmp))
        self.assertEqual("do not touch\n", victim.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions required")
    def test_readonly_directory_apply_fails_without_changes_or_success(self):
        self.cfg()
        (self.target / SETTINGS_NAME).write_text("# keep me\n", encoding="utf-8", newline="\n")
        original_mode = stat.S_IMODE(self.target.stat().st_mode)
        try:
            os.chmod(self.target, 0o500)
            probe = self.target / "write_probe"
            try:
                probe.write_text("x", encoding="utf-8", newline="\n")
            except OSError:
                pass
            else:
                probe.unlink()
                self.skipTest("directory writes not prohibited here (running as root?); readonly failure unverified")
            before = tree(self.tmp)
            result = self.install("--target-dir", self.target, "--apply")
            self.assertNotEqual(0, result.rc, result)
            self.assertNotIn("Traceback", result.err, result)
            self.assertNotIn("verified", result.out, result)
            self.assertEqual(before, tree(self.tmp), "a failed apply must change nothing")
        finally:
            os.chmod(self.target, original_mode)
        self.assertEqual("# keep me\n", (self.target / SETTINGS_NAME).read_text(encoding="utf-8"))
        self.assertEqual([], [n for n in os.listdir(self.target) if n.endswith(".bak")])

    def test_user_scope_uses_home_and_ignores_claude_config_dir(self):
        self.cfg()
        before = tree(self.home)
        result = self.install("--scope", "user")
        self.assertEqual(0, result.rc, result)
        self.assertIn(json.dumps(str(self.home / ".claude" / SETTINGS_NAME))[1:-1], result.out)
        self.assertNotIn("elsewhere", result.out)
        self.assertEqual(before, tree(self.home), "preview writes nothing")
        applied = self.install("--scope", "user", "--apply")
        self.assertEqual(0, applied.rc, applied)
        self.assertNotIn(MARKER, applied.out + applied.err, "account state is never printed")
        after = tree(self.home)
        self.assertEqual({f".claude/{SETTINGS_NAME}"}, set(after) - set(before))
        self.assertEqual(before, {k: after[k] for k in before}, "existing settings and account state preserved")
        self.assertFalse((self.tmp / "elsewhere").exists())

    def test_project_scope_uses_git_toplevel_and_worktrees(self):
        if shutil.which("git", path=self.env["PATH"]) is None:
            self.skipTest("git not available; project scope unverified")
        repo = self.tmp / "repo"
        (repo / "sub").mkdir(parents=True)
        identity = ["-c", "user.name=Fake", "-c", f"user.email=fake{AT}example.com"]
        for args in (["init", "-q"], [*identity, "commit", "-q", "--allow-empty", "-m", "i"],
                     ["worktree", "add", "-q", str(self.tmp / "wt"), "-b", "fake-branch"]):
            subprocess.run(["git", *args], cwd=repo, env=self.env, check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        self.cfg()
        before = tree(self.tmp)
        result = self.install(cwd=repo / "sub")
        self.assertEqual(0, result.rc, result)
        self.assertIn(json.dumps(str(repo / ".claude" / SETTINGS_NAME))[1:-1], result.out)
        self.assertEqual(before, tree(self.tmp), "preview must not create .claude")
        self.assertEqual(0, self.install("--apply", cwd=self.tmp / "wt").rc)
        self.assertTrue((self.tmp / "wt" / ".claude" / SETTINGS_NAME).is_file())
        self.assertFalse((repo / ".claude").exists())
        self.assertEqual(result.out, self.install("--scope", "project", cwd=repo / "sub").out)

    def test_project_scope_outside_repository_fails(self):
        self.cfg()
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            self.assert_clean_failure(self.install(*flags))
        self.assertEqual(before, tree(self.tmp))


class PresetsTest(Base):
    """Top-level presets: validation and Bash allow translation (autonomy R1, stage 1)."""

    def with_presets(self, value, **kw):
        path = self.aux / "agent-permission.toml"
        path.write_text(f"presets = {value}\n" + config(**kw), encoding="utf-8", newline="\n")
        return self.run_tool(GENERATE, "--config", path)

    def test_unknown_and_wrong_type_presets_fail_cleanly(self):
        for label, value in {"unknown": '["secret_marker_preset"]', "not array": '"readonly_git"', "int": "3",
                             "entry type": "[1]", "mixed": '["readonly_git", 2]'}.items():
            with self.subTest(label):
                self.assert_clean_failure(self.with_presets(value), secret="secret_marker_preset")

    def test_readonly_git_and_common_build_become_bash_allow_entries(self):
        result = self.with_presets('["readonly_git", "common_build"]')
        self.assertEqual(0, result.rc, result)
        allow = permissions(result.out)["allow"]
        wanted = ["git status", "git diff", "git log", "git show", "ls", "cat", "rg",
                  "pytest", "python3 -m unittest", "npm test", "make test"]
        for command in wanted:
            self.assertIn(f"Bash({command} *)", allow, command)
        self.assertEqual(len(allow), len(set(allow)))

    def test_presets_never_remove_ask_and_never_duplicate(self):
        owner = {"command_prefixes": [["git", "status"]]}
        deny = {"command_prefixes": [["git", "diff"]]}
        plain = permissions(self.gen(allow=owner, deny=deny).out)
        result = self.with_presets('["readonly_git", "readonly_git"]', allow=owner, deny=deny)
        self.assertEqual(0, result.rc, result)
        perms = permissions(result.out)
        self.assertEqual(plain["ask"], perms["ask"], "presets must not remove any ask entry")
        self.assertIn("Bash(git push *)", perms["ask"])
        self.assertEqual(1, perms["allow"].count("Bash(git status *)"), "owner and preset entry dedup")
        self.assertIn("Bash(git log *)", perms["allow"], "an entry solely from presets is emitted")
        self.assertNotIn("Bash(git log *)", plain["allow"])
        self.assertIn("Bash(git diff *)", perms["deny"], "an exact owner deny wins over a preset")
        self.assertNotIn("Bash(git diff *)", perms["allow"] + perms["ask"])
        for key in LISTS:
            self.assertEqual(len(perms[key]), len(set(perms[key])), key)

    def test_preset_helpers_are_pure_immutable_and_raise_value_error(self):
        import permission_presets as P

        self.assertEqual(("readonly_git", "common_build"), P.validate_presets(["readonly_git", "common_build", "readonly_git"]))
        self.assertEqual((), P.validate_presets(None))
        self.assertEqual(P.preset_argvs(["readonly_git"]), P.preset_argvs(["readonly_git", "readonly_git"]))
        with self.assertRaises(TypeError):
            P.PRESETS["extra"] = ()
        self.assertTrue(all(isinstance(argvs, tuple) and all(isinstance(a, tuple) for a in argvs)
                            for argvs in P.PRESETS.values()))
        for bad in ("readonly_git", 3, [1], ["secret_marker_preset"], ["readonly_git", 2]):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                P.validate_presets(bad)
            self.assertNotIn("secret_marker", str(caught.exception))


class AutonomyCliTest(Base):
    """CLI --autonomy opt-in (autonomy R1, RED); every run is a fake-config subprocess.

    --autonomy is a boolean flag: the TOML mode alone selects strict, normal or full.
    """

    # The control-plane paths, relative to each workspace root; only Edit entries, never Write(path).
    CONTROL_PLANE = ("agent-permission.toml", "AGENTS.md", "CLAUDE.md", ".claude/settings*.json", ".codex/rules/*")

    def snippet(self, *flags, **kw):
        result = self.run_tool(GENERATE, "--config", self.cfg(**kw), *flags)
        self.assertEqual(0, result.rc, result)
        return json.loads(section(result.out, "JSON SNIPPET")), result

    @classmethod
    def control_denies(cls, data):
        return [e for e in data["permissions"]["deny"]
                if e.startswith("Edit(") and any(e.endswith(f"/{p})") for p in cls.CONTROL_PLANE)]

    def test_default_output_has_no_sandbox_or_mode(self):
        base, _ = self.snippet(mode="strict")
        self.assertEqual({"permissions"}, set(base))
        self.assertNotIn("defaultMode", base["permissions"])
        explicit, _ = self.snippet("--autonomy", mode="strict")
        self.assertEqual(base, explicit, "strict autonomy is the unchanged base output")

    def test_explicit_network_modes_and_denies(self):
        deny = {"domains": ["blocked.example.org"]}
        for mode in ("unrestricted", "offline"):
            data, result = self.snippet("--autonomy", network_mode=mode, deny=deny)
            self.assertTrue(data["sandbox"]["enabled"])
            self.assertNotIn("network", data["sandbox"])
            self.assertIn("WebFetch(domain:blocked.example.org)", data["permissions"]["deny"])
            self.assertIn(f"network: {mode} not enforced", result.out)
        allow = {"domains": ["api.example.org"]}
        for hosts in ([], ["API.example.org", "blocked.example.org"]):
            data, result = self.snippet("--autonomy", network_mode="allowlist", domains=hosts,
                                        allow=allow, deny=deny)
            self.assertEqual({"allowedDomains": ["api.example.org"]}, data["sandbox"]["network"])
            self.assertIn("runtime pending", result.out)

    def test_normal_autonomy_enables_sandbox_and_accept_edits(self):
        data, result = self.snippet("--autonomy", mode="normal", workspaces=["~/project", "/fake/root"],
                                    domains=["api.example.com"], deny={"command_prefixes": [["fakecli", "wipe"]]})
        self.assertEqual("acceptEdits", data["permissions"]["defaultMode"])
        sandbox = data["sandbox"]
        self.assertIs(True, sandbox["enabled"])
        self.assertIs(True, sandbox["autoAllowBashIfSandboxed"])
        for root in ("~/project", "/fake/root"):
            self.assertIn(root, data["permissions"]["additionalDirectories"], root)
            self.assertIn(root, sandbox["filesystem"]["allowWrite"], root)
        self.assertEqual(["api.example.com"], sandbox["network"]["allowedDomains"])
        deny = data["permissions"]["deny"]
        for anchor in ("~/project", "//fake/root"):
            for path in self.CONTROL_PLANE:
                self.assertIn(f"Edit({anchor}/{path})", deny, f"{anchor}/{path}")
        every = [e for key in LISTS for e in data["permissions"][key]]
        self.assertEqual([], [e for e in every if e.startswith("Write(")], "Write(path) is never generated")
        self.assertIn("Bash(fakecli wipe *)", deny)

    def test_full_autonomy_bypasses_with_owner_deny_and_no_category_ask(self):
        data, _ = self.snippet("--autonomy", mode="full", deny={"command_prefixes": [["fakecli", "wipe"]]})
        self.assertEqual("bypassPermissions", data["permissions"]["defaultMode"])
        self.assertIn("Bash(fakecli wipe *)", data["permissions"]["deny"])
        self.assertEqual([], data["permissions"]["ask"])
        self.assertTrue(self.control_denies(data))
        self.assertTrue([p for p in data["sandbox"]["filesystem"]["denyWrite"] if ".claude" in p],
                        "sandbox write protection for the control plane")

    def test_explicit_protect_control_plane_false_emits_no_denials_and_one_warning(self):
        text = config(mode="normal") + "[autonomy]\nprotect_control_plane = false\n"
        result = self.run_tool(GENERATE, "--config", self.cfg(text), "--autonomy")
        self.assertEqual(0, result.rc, result)
        data = json.loads(section(result.out, "JSON SNIPPET"))
        self.assertEqual([], self.control_denies(data))
        self.assertEqual([], [p for p in data.get("sandbox", {}).get("filesystem", {}).get("denyWrite", [])
                              if ".claude" in p])
        warnings = [l for l in result.err.splitlines() if l.startswith("WARNING:") and "control plane" in l]
        self.assertEqual(1, len(warnings), result.err)

    def test_sandbox_allow_write_omits_only_roots_with_sandbox_wildcards(self):
        # R1a item 1: *, ?, ** and a paired [...] class are sandbox wildcards on macOS with no documented literal
        # form; braces are literal there, so such roots stay. The documented exception, a whole component with a
        # descending range such as [user-id], is literal and stays; an ascending [a-z] is still omitted.
        roots = ["/fake/a*b", "/fake/q?x", "/fake/x**", "/fake/[br]", "/fake/[a-z]", "/fake/{c}", "~/project",
                 "/fake/[user-id]"]
        data, result = self.snippet("--autonomy", mode="normal", workspaces=roots)
        self.assertEqual(["/fake/{c}", "~/project", "/fake/[user-id]"],
                         data["sandbox"]["filesystem"]["allowWrite"])
        self.assertEqual(roots, data["permissions"]["additionalDirectories"], "directories keep every root")
        report = section(result.out, "COVERAGE REPORT")
        for i in range(5):
            lines = [l for l in report.splitlines()
                     if l.startswith(f"not translated: workspaces[{i}]:") and "allowWrite" in l]
            self.assertEqual(1, len(lines), report)
            self.assertIn("sandbox wildcard", lines[0])
            self.assertIn("additionalDirectories", lines[0])
        self.assertNotRegex(report, r"workspaces\[[567]\]:.*allowWrite")
        for raw in ("a*b", "q?x"):
            self.assertNotIn(raw, report, "raw root values are never echoed")

    def test_fail_if_unavailable_only_for_full_with_protection(self):
        full, result = self.snippet("--autonomy", mode="full")
        self.assertIs(True, full["sandbox"].get("failIfUnavailable"))
        lines = [l for l in section(result.out, "COVERAGE REPORT").splitlines() if "failIfUnavailable" in l]
        self.assertEqual(1, len(lines), result.out)
        self.assertIn("not a guarantee", lines[0])
        normal, _ = self.snippet("--autonomy", mode="normal")
        self.assertNotIn("failIfUnavailable", normal["sandbox"])
        text = config(mode="full") + "[autonomy]\nprotect_control_plane = false\n"
        run = self.run_tool(GENERATE, "--config", self.cfg(text), "--autonomy")
        self.assertEqual(0, run.rc, run)
        self.assertNotIn("failIfUnavailable", section(run.out, "JSON SNIPPET"))
        base, _ = self.snippet(mode="full")
        self.assertNotIn("sandbox", base)

    def test_whole_tool_bash_ask_disables_sandbox_auto_allow(self):
        # R1a item 4: an effective whole-tool Bash ask must not be auto-allowed by the generated sandbox.
        cats = {"fake_shell": {"tools": ["Bash"]}}
        unprotected = config(mode="normal", cats=cats) + "[autonomy]\nprotect_control_plane = false\n"
        cases = {
            "normal": dict(mode="normal", cats=cats),
            "normal, allow loses to ask": dict(mode="normal", cats=cats, allow={"tools": ["Bash"]}),
            "full protected": dict(mode="full", cats=cats),
            "normal unprotected": unprotected,
        }
        for label, kw in cases.items():
            with self.subTest(label):
                if isinstance(kw, str):
                    run = self.run_tool(GENERATE, "--config", self.cfg(kw), "--autonomy")
                    self.assertEqual(0, run.rc, run)
                    data, result = json.loads(section(run.out, "JSON SNIPPET")), run
                else:
                    data, result = self.snippet("--autonomy", **kw)
                self.assertIs(False, data["sandbox"].get("autoAllowBashIfSandboxed"))
                report = section(result.out, "COVERAGE REPORT")
                lines = [l for l in report.splitlines() if "autoAllowBashIfSandboxed" in l and "Bash ask" in l]
                self.assertEqual(1, len(lines), report)
                if label == "full protected":
                    self.assertEqual("bypassPermissions", data["permissions"]["defaultMode"], "mode unchanged")
                    self.assertEqual([], data["permissions"]["ask"], "no category ask added in full")
                else:
                    self.assertIn("Bash", data["permissions"]["ask"])
        # Scoped Bash asks keep the existing auto-allow and add no line.
        data, result = self.snippet("--autonomy", mode="normal")
        self.assertIn("Bash(git push *)", data["permissions"]["ask"])
        self.assertIs(True, data["sandbox"]["autoAllowBashIfSandboxed"])
        self.assertNotIn("Bash ask", section(result.out, "COVERAGE REPORT"))

    def test_toml_default_mode_auto_is_rejected_with_human_approval_explanation(self):
        path = self.aux / "agent-permission.toml"
        path.write_text('defaultMode = "auto"\n' + config(), encoding="utf-8", newline="\n")
        for flags in ((), ("--autonomy",)):
            result = self.run_tool(GENERATE, "--config", path, *flags)
            self.assert_clean_failure(result)
            self.assertIn("auto", result.err)
            self.assertRegex(result.err.lower(), r"human|approval")


class AutonomyInstallerTest(Base):
    def test_installer_writes_same_json_as_generator_and_leaves_settings_alone(self):
        path = self.cfg(mode="normal", workspaces=["~/project"], domains=["api.example.com"])
        run = self.run_tool(GENERATE, "--config", path, "--autonomy")
        self.assertEqual(0, run.rc, run)
        generated = section(run.out, "JSON SNIPPET")
        self.assertIn("sandbox", generated)
        before = tree(self.tmp)
        result = self.install("--target-dir", self.target, "--autonomy", "--apply")
        self.assertEqual(0, result.rc, result)
        after = tree(self.tmp)
        self.assertEqual({f"claude_dir/{SETTINGS_NAME}"}, set(after) - set(before))
        # The installer adds exactly the protection for its own destination (R1a item 2); everything else is the
        # generator's JSON SNIPPET, so the written file equals that plus the two destination entries, byte for byte.
        expected = json.loads(generated)
        dest = str(self.target / SETTINGS_NAME)
        expected["permissions"]["deny"] = sorted([*expected["permissions"]["deny"], "Edit(" + edit_anchor(dest) + ")"])
        if os.name == "nt":
            self.assertIn("sandbox denyWrite omitted", result.out)
        else:
            expected["sandbox"]["filesystem"]["denyWrite"] = sorted([*expected["sandbox"]["filesystem"]["denyWrite"], dest])
        self.assertEqual((json.dumps(expected, indent=2, ensure_ascii=True) + "\n").encode("utf-8"),
                         after[f"claude_dir/{SETTINGS_NAME}"])
        self.assertEqual(section(result.out, "JSON SNIPPET").encode("utf-8"), after[f"claude_dir/{SETTINGS_NAME}"])
        self.assertEqual(before, {k: after[k] for k in before}, "settings.json and account state stay identical")
        self.assertEqual('{"fakekeep": true}\n', (self.target / "settings.json").read_text(encoding="utf-8"))

    def test_installer_destination_is_protected_and_preview_matches_the_artifact(self):
        for mode in ("normal", "full"):
            with self.subTest(mode):
                self.cfg(mode=mode, workspaces=["~/project"])
                dest = str(self.target / SETTINGS_NAME)
                before = tree(self.tmp)
                preview = self.install("--target-dir", self.target, "--autonomy")
                self.assertEqual(0, preview.rc, preview)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                data = json.loads(section(preview.out, "JSON SNIPPET"))
                self.assertIn("Edit(" + edit_anchor(dest) + ")", data["permissions"]["deny"])
                if os.name == "nt":
                    self.assertNotIn(Path(dest).as_posix(), data["sandbox"]["filesystem"]["denyWrite"])
                    self.assertIn("sandbox denyWrite omitted", section(preview.out, "COVERAGE REPORT"))
                else:
                    self.assertIn(dest, data["sandbox"]["filesystem"]["denyWrite"])
                self.assertNotIn("not guaranteed to be covered", section(preview.out, "COVERAGE REPORT"))
                applied = self.install("--target-dir", self.target, "--autonomy", "--apply")
                self.assertEqual(0, applied.rc, applied)
                self.assertEqual(section(preview.out, "JSON SNIPPET").encode("utf-8"),
                                 (self.target / SETTINGS_NAME).read_bytes(), "preview shows the installed artifact")
        # Protection off: no destination entries; the standalone generator says it cannot know the destination.
        self.cfg(config(mode="normal") + "[autonomy]\nprotect_control_plane = false\n")
        off = self.install("--target-dir", self.target, "--autonomy")
        self.assertEqual(0, off.rc, off)
        self.assertNotIn(SETTINGS_NAME, section(off.out, "JSON SNIPPET"))
        self.cfg(mode="normal")
        alone = self.run_tool(GENERATE, "--config", self.aux / "agent-permission.toml", "--autonomy")
        self.assertIn("cannot know", section(alone.out, "COVERAGE REPORT"))

    def test_unusual_destination_characters_report_per_layer_gaps_without_broadening(self):
        self.cfg(mode="normal")
        cases = {"odd[x]": ("Edit deny", "sandbox denyWrite"), "odd{x}": ("Edit deny",),
                 "st*r": ("Edit deny", "sandbox denyWrite")}
        if os.name == "nt":
            cases["odd{x}"] = ("Edit deny", "sandbox denyWrite")
        for name, gaps in cases.items():
            with self.subTest(name):
                target = self.tmp / name / ".claude"
                if os.name == "nt" and "*" in name:
                    # Exercise translation directly for a forbidden Windows filename.
                    built = G.build(str(self.aux / "agent-permission.toml"), autonomy=True,
                                    destination=str(target / SETTINGS_NAME))
                    data, report = json.loads(built.snippet), built.report
                else:
                    result = self.install("--target-dir", target, "--autonomy")
                    self.assertEqual(0, result.rc, result)
                    data = json.loads(section(result.out, "JSON SNIPPET"))
                    report = section(result.out, "COVERAGE REPORT")
                every = data["permissions"]["deny"] + data["sandbox"]["filesystem"]["denyWrite"]
                emitted = [e for e in every if name in e]
                lines = [l for l in report.splitlines() if "installer destination" in l and "omitted" in l]
                self.assertEqual(len(gaps), len(lines), report)
                for layer in gaps:
                    self.assertTrue(any(layer in l for l in lines), layer)
                if name == "odd{x}" and os.name != "nt":
                    self.assertEqual([str(target / SETTINGS_NAME)], emitted, "braces stay literal in the sandbox")
                else:
                    self.assertEqual([], emitted, "a wildcard destination is never emitted as a broadened rule")

    def test_autonomy_is_opt_in_for_the_installer_and_next_steps_prefer_one_settings_file(self):
        self.cfg(mode="normal", workspaces=["~/project"])
        plain = self.install("--target-dir", self.target)
        autonomous = self.install("--target-dir", self.target, "--autonomy")
        self.assertEqual(0, plain.rc, plain)
        self.assertEqual(0, autonomous.rc, autonomous)
        self.assertNotIn("sandbox", section(plain.out, "JSON SNIPPET"))
        self.assertIn("sandbox", section(autonomous.out, "JSON SNIPPET"))
        for text in (plain.out, autonomous.out):
            self.assertIn("--settings", text)
            for phrase in ("--apply is off by default", "settings.json", "permissions.allow", "permissions.ask",
                           "permissions.deny"):
                self.assertIn(phrase, text)


class InstructionFilesTest(Base):
    """[autonomy] protect_instruction_files: an optional boolean, true by default. False, under --autonomy with
    control-plane protection, leaves AGENTS.md and CLAUDE.md editable and protects the standalone Claude rule file
    .claude/rules/agent-permission.md and .codex/config.toml at each base instead; protect_control_plane = false
    still wins."""

    KEY = "protect_instruction_files"
    RULE = ".claude/rules/agent-permission.md"
    CODEX = ".codex/config.toml"
    FREED = ("AGENTS.md", "CLAUDE.md")

    def toml(self, mode="normal", instruction=None, control=None, **kw):
        keys = [f"{k} = {str(v).lower()}\n" for k, v in (("protect_control_plane", control), (self.KEY, instruction))
                if v is not None]
        return config(mode=mode, **kw) + ("[autonomy]\n" + "".join(keys) if keys else "")

    def run_gen(self, *flags, **kw):
        result = self.run_tool(GENERATE, "--config", self.cfg(self.toml(**kw)), *flags)
        self.assertEqual(0, result.rc, result)
        return result

    def shifted(self, entries, end):
        # The false-case list derived from the true-case one: each base's AGENTS.md becomes its rule file plus its
        # .codex/config.toml and CLAUDE.md is dropped; every other entry (platform settings files, destination) is
        # kept as is.
        out = []
        for entry in entries:
            if entry.endswith(f"/AGENTS.md{end}"):
                base = entry[:-len(f"AGENTS.md{end}")]
                out += [base + self.RULE + end, base + self.CODEX + end]
            elif not entry.endswith(f"/CLAUDE.md{end}"):
                out.append(entry)
        return sorted(out)

    def expected_off(self, snippet):
        data = json.loads(snippet)
        deny, write = data["permissions"]["deny"], data["sandbox"]["filesystem"]["denyWrite"]
        for name in self.FREED:
            self.assertTrue([e for e in deny if e.startswith("Edit(") and e.endswith(f"/{name})")], name)
            self.assertTrue([p for p in write if p.endswith(f"/{name}")], name)
        self.assertNotIn(self.RULE, snippet, "the default protects the instruction files, not the rule file")
        self.assertNotIn(self.CODEX, snippet, "the default Claude output does not protect the Codex config")
        data["permissions"]["deny"] = self.shifted(deny, ")")
        data["sandbox"]["filesystem"]["denyWrite"] = self.shifted(write, "")
        return json.dumps(data, indent=2, ensure_ascii=True) + "\n"

    def explanation(self, result):
        return [l for l in section(result.out, "COVERAGE REPORT").splitlines() if self.KEY in l]

    def test_instruction_files_false_moves_protection_to_the_standalone_rule(self):
        work = self.work.as_posix()
        for mode in ("normal", "full"):
            with self.subTest(mode):
                on = section(self.run_gen("--autonomy", mode=mode).out, "JSON SNIPPET")
                off = section(self.run_gen("--autonomy", mode=mode, instruction=False).out, "JSON SNIPPET")
                self.assertEqual(self.expected_off(on), off, "exact ordered delta from the default output")
                data = json.loads(off)
                deny, write = data["permissions"]["deny"], data["sandbox"]["filesystem"]["denyWrite"]
                for name in (self.RULE, self.CODEX):
                    for entry in (f"Edit(~/project/{name})", f"Edit({edit_anchor(self.work)}/{name})"):
                        self.assertIn(entry, deny)
                    for path in (f"~/project/{name}", f"{work}/{name}"):
                        self.assertIn(path, write)
                self.assertEqual([], [e for e in deny + write if re.search(r"/(AGENTS|CLAUDE)\.md\)?$", e)])
                on_data = json.loads(on)
                self.assertEqual([p for p in on_data["sandbox"]["filesystem"]["denyWrite"] if ".claude/settings" in p],
                                 [p for p in write if ".claude/settings" in p], "platform settings files are kept")
                self.assertEqual([], [e for e in deny + write if e.startswith("Write(")])

    def test_toggle_matrix_for_normal_and_full(self):
        for mode in ("normal", "full"):
            for control in (None, True, False):
                for instruction in (None, True, False):
                    with self.subTest(mode=mode, control=control, instruction=instruction):
                        result = self.run_gen("--autonomy", mode=mode, control=control, instruction=instruction)
                        data = json.loads(section(result.out, "JSON SNIPPET"))
                        every = data["permissions"]["deny"] + data.get("sandbox", {}).get("filesystem", {}).get(
                            "denyWrite", [])
                        protected = control is not False
                        rule = [e for e in every if self.RULE in e]
                        codex = [e for e in every if self.CODEX in e]
                        freed = [e for e in every if re.search(r"/(AGENTS|CLAUDE)\.md\)?$", e)]
                        self.assertEqual(protected and instruction is False, bool(rule), every)
                        self.assertEqual(protected and instruction is False, bool(codex), every)
                        self.assertEqual(protected and instruction is not False, bool(freed), every)

    def test_protect_control_plane_false_wins_with_no_standalone_protection(self):
        for mode in ("normal", "full"):
            with self.subTest(mode):
                alone = self.run_gen("--autonomy", mode=mode, control=False)
                both = self.run_gen("--autonomy", mode=mode, control=False, instruction=False)
                self.assertEqual(section(alone.out, "JSON SNIPPET"), section(both.out, "JSON SNIPPET"))
                self.assertNotIn(self.RULE, section(both.out, "JSON SNIPPET"))
                warnings = [l for l in both.err.splitlines() if l.startswith("WARNING:") and "control plane" in l]
                self.assertEqual(1, len(warnings), both.err)
                self.assertEqual([], self.explanation(alone))
                lines = self.explanation(both)
                self.assertEqual(1, len(lines), lines)
                for phrase in ("protect_control_plane = false wins", f"{self.RULE} not protected"):
                    self.assertIn(phrase, lines[0])

    def test_explicit_false_has_one_report_explanation(self):
        for mode in ("normal", "full"):
            for flags in (("--autonomy",), ("--autonomy", "--verbose")):
                with self.subTest(mode=mode, flags=flags):
                    lines = self.explanation(self.run_gen(*flags, mode=mode, instruction=False))
                    self.assertEqual(1, len(lines), lines)
                    line = lines[0].lower()
                    for phrase in ("agents.md", "claude.md", "editable", "user request", "rule block", self.RULE, "live, direct approval", "already merged"):
                        self.assertIn(phrase, line, phrase)
                    self.assertRegex(line, r"manual(ly)? mov")
                    for instruction in (None, True):
                        self.assertEqual([], self.explanation(self.run_gen(*flags, mode=mode, instruction=instruction)))

    def test_explicit_false_reports_the_left_behind_rule_block_once(self):
        def block_lines(result):
            return [l for l in section(result.out, "COVERAGE REPORT").splitlines() if "rule block" in l.lower()]

        for mode in ("normal", "full"):
            for flags in (("--autonomy",), ("--autonomy", "--verbose")):
                with self.subTest(mode=mode, flags=flags):
                    lines = block_lines(self.run_gen(*flags, mode=mode, instruction=False))
                    self.assertEqual(1, len(lines), lines)
                    line = lines[0].lower()
                    for phrase in ("no longer write-protect", "rule block left there",
                                   f"manually move that block into {self.RULE}"):
                        self.assertIn(phrase, line, phrase)
                    # The protection inventory and the partial/runtime caveat have their own lines.
                    for repeated in (self.CODEX, "denywrite", "partial", "runtime"):
                        self.assertNotIn(repeated, line, repeated)
                    for instruction in (None, True):
                        self.assertEqual([], block_lines(self.run_gen(*flags, mode=mode, instruction=instruction)))
                    both = self.run_gen(*flags, mode=mode, control=False, instruction=False)
                    self.assertEqual([], block_lines(both), "the global opt-out leaves no block to move into protection")
                    notice = self.explanation(both)
                    self.assertEqual(1, len(notice), notice)
                    for phrase in ("protect_control_plane = false wins", f"{self.RULE} not protected"):
                        self.assertIn(phrase, notice[0])

    def test_explicit_true_is_byte_identical_to_absence(self):
        for mode in ("strict", "normal", "full"):
            for control in (None, False):
                for flags in ((), ("--verbose",), ("--autonomy",), ("--autonomy", "--verbose")):
                    with self.subTest(mode=mode, control=control, flags=flags):
                        absent = self.run_gen(*flags, mode=mode, control=control)
                        explicit = self.run_gen(*flags, mode=mode, control=control, instruction=True)
                        self.assertEqual((absent.out, absent.err), (explicit.out, explicit.err))
        self.cfg(self.toml())
        absent = self.install("--target-dir", self.target, "--autonomy")
        self.cfg(self.toml(instruction=True))
        explicit = self.install("--target-dir", self.target, "--autonomy")
        self.assertEqual(0, absent.rc, absent)
        self.assertEqual((absent.out, absent.err), (explicit.out, explicit.err))

    def test_without_autonomy_false_leaves_native_output_unchanged(self):
        for mode in ("strict", "normal", "full"):
            for flags in ((), ("--verbose",)):
                with self.subTest(mode=mode, flags=flags):
                    absent = self.run_gen(*flags, mode=mode)
                    off = self.run_gen(*flags, mode=mode, instruction=False)
                    self.assertEqual(section(absent.out, "JSON SNIPPET"), section(off.out, "JSON SNIPPET"))
                    self.assertEqual(absent.err, off.err)
                    self.assertNotIn(self.RULE, section(off.out, "JSON SNIPPET"))
                    self.assertNotIn("sandbox", json.loads(section(off.out, "JSON SNIPPET")))

    def test_non_boolean_values_are_rejected_like_protect_control_plane(self):
        for value in ('"secret_marker_value"', '"false"', "1", "0", "[]", "{}"):
            text = config(mode="normal") + f"[autonomy]\n{self.KEY} = {value}\n"
            for flags in ((), ("--autonomy",)):
                with self.subTest(value=value, flags=flags):
                    result = self.run_tool(GENERATE, "--config", self.cfg(text), *flags)
                    self.assert_clean_failure(result, secret="secret_marker")
                    self.assertIn(f"autonomy.{self.KEY}: must be true or false", result.err)
            with self.subTest(value=value, installer=True):
                before = tree(self.tmp)
                self.assert_clean_failure(self.install("--target-dir", self.target, "--autonomy", "--apply"),
                                          secret="secret_marker")
                self.assertEqual(before, tree(self.tmp), "an invalid value writes nothing")

    def test_installer_keeps_its_destination_and_applies_the_previewed_delta(self):
        dest = str(self.target / SETTINGS_NAME)
        for mode in ("normal", "full"):
            with self.subTest(mode):
                self.cfg(self.toml(mode=mode))
                on = self.install("--target-dir", self.target, "--autonomy")
                self.assertEqual(0, on.rc, on)
                self.cfg(self.toml(mode=mode, instruction=False))
                before = tree(self.tmp)
                off = self.install("--target-dir", self.target, "--autonomy")
                self.assertEqual(0, off.rc, off)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                snippet = section(off.out, "JSON SNIPPET")
                self.assertEqual(self.expected_off(section(on.out, "JSON SNIPPET")), snippet)
                data = json.loads(snippet)
                self.assertIn("Edit(" + edit_anchor(dest) + ")", data["permissions"]["deny"])
                if os.name == "nt":
                    self.assertNotIn(Path(dest).as_posix(), data["sandbox"]["filesystem"]["denyWrite"])
                    self.assertIn("sandbox denyWrite omitted", section(off.out, "COVERAGE REPORT"))
                else:
                    self.assertIn(dest, data["sandbox"]["filesystem"]["denyWrite"])
                self.assertIn(json.dumps(dest)[1:-1], off.out, "the install destination is unchanged")
                applied = self.install("--target-dir", self.target, "--autonomy", "--apply")
                self.assertEqual(0, applied.rc, applied)
                self.assertEqual(snippet.encode("utf-8"), (self.target / SETTINGS_NAME).read_bytes())


class SourcePolicyTest(unittest.TestCase):
    """Static checks: standard library only, no network, no model or Claude CLI."""

    NETWORK = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "telnetlib", "xmlrpc", "asyncio", "requests", "anthropic"}
    LOCAL = {"generate_codex", "install_codex", "generate_claude_code", "install_claude_code",
             "permission_presets", "_common"}
    PRESETS = ROOT / "tools" / "permission_presets.py"

    def test_tools_use_only_stdlib_shared_helpers_and_no_network(self):
        for path in (GENERATE, INSTALL, self.PRESETS):
            tree_ = ast.parse(path.read_text(encoding="utf-8"))
            self.assertIsNotNone(ast.get_docstring(tree_), f"{path.name} needs a public English docstring")
            names = set()
            for node in ast.walk(tree_):
                if isinstance(node, ast.Import):
                    names |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names.add((node.module or "").split(".")[0])
            self.assertEqual(set(), names - set(sys.stdlib_module_names) - self.LOCAL, path.name)
            self.assertEqual(set(), names & self.NETWORK, path.name)
            self.assertNotIn("subprocess", names, "git is spawned only by the shared Codex helper")


class PublicCheckCoverageTest(unittest.TestCase):
    """The public-file checker scans the adapter's tools, doc and test; nothing is weakened."""

    ADDED = ("docs/adapters_claude_code.md", "tools/generate_claude_code.py", "tools/install_claude_code.py",
             "tests/generate_claude_code_test.py")

    def test_new_files_are_scanned_and_planted_counterexamples_are_reported(self):
        import check_public_files as C

        for rel in self.ADDED:
            self.assertIn(rel, C.FILES)
        samples = {
            "macOS home path detected on line(s) 1": "/U" + "sers/fakeperson/project\n",
        }
        for expected, sample in samples.items():
            with tempfile.TemporaryDirectory() as raw:
                root = os.path.realpath(raw)
                for rel in self.ADDED:
                    path = os.path.join(root, *rel.split("/"))
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    Path(path).write_text(sample, encoding="utf-8", newline="\n")
                errors, _ = C.run(root)
            for rel in self.ADDED:
                self.assertIn(f"{rel}: {expected}", errors)

    def test_clean_new_files_pass_the_scanner_unchanged(self):
        import check_public_files as C

        with tempfile.TemporaryDirectory() as raw:
            root = os.path.realpath(raw)
            for rel in self.ADDED:
                path = os.path.join(root, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).write_text("Fake public English text.\n", encoding="utf-8", newline="\n")
            errors, _ = C.run(root)
        self.assertEqual([], [e for e in errors if any(e.startswith(rel + ":") for rel in self.ADDED)])


if __name__ == "__main__":
    unittest.main()
