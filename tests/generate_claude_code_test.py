#!/usr/bin/env python3
"""Acceptance tests for tools/generate_claude_code.py and tools/install_claude_code.py.

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). Every CLI run is a subprocess with a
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


def permissions(out):
    return json.loads(section(out, "JSON SNIPPET"))["permissions"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="apk-claude-")))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home, self.work, self.aux, self.pyc = (self.tmp / n for n in ("home", "work", "aux", "pyc"))
        self.target = self.tmp / "claude_dir"
        for d in (self.home / ".claude", self.work, self.aux, self.pyc, self.target):
            d.mkdir(parents=True)
        # Fake account state; nothing may read it into output, change or remove it.
        (self.home / ".claude" / "settings.json").write_text(f'{{"fake": "{MARKER}_settings"}}\n')
        (self.home / ".claude.json").write_text(f'{{"fakeAccount": "{MARKER}_account"}}\n')
        (self.target / "settings.json").write_text('{"fakekeep": true}\n')
        self.env = {
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "elsewhere"), "PYTHONPYCACHEPREFIX": str(self.pyc),
            "PYTHONUTF8": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
        }
        self.before_pycache = set(ROOT.joinpath("tools").rglob("__pycache__"))

    def tearDown(self):
        self.assertEqual(self.before_pycache, set(ROOT.joinpath("tools").rglob("__pycache__")))
        self.assertEqual([], list(self.pyc.rglob("*")), "bytecode must not be written")

    def cfg(self, text=None, **kw):
        path = self.aux / "agent-permission.toml"
        path.write_text(config(**kw) if text is None else text, encoding="utf-8")
        return path

    def run_tool(self, script, *args, cwd=None):
        proc = subprocess.run([sys.executable, "-B", str(script), *map(str, args)], cwd=str(cwd or self.work),
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        return Result(proc)

    def gen(self, **kw):
        result = self.run_tool(GENERATE, "--config", self.cfg(**kw))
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
        result = self.gen(allow={"command_prefixes": [["fakecli", "status"]], "paths": ["~/project/notes/ok/**"]},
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
        bad = ["mcp__fake_server__*", "mcp__fake_server__tool(arg)", "mcp__Fake Server__tool", "mcp__only", "FakeTool"]
        result = self.gen(allow={"tools": [good]}, deny={"tools": bad}, cats={"fake_mcp": {"tools": ["mcp__other__send"]}})
        perms = permissions(result.out)
        self.assertIn(good, perms["allow"])
        self.assertIn("mcp__other__send", perms["ask"])
        every = [e for key in LISTS for e in perms[key]]
        for name in bad:
            self.assertNotIn(name, every, name)
        self.assertEqual([], [e for e in perms["deny"]], "no invalid tool may become a deny entry")
        report = section(result.out, "COVERAGE REPORT")
        for index in range(len(bad)):
            self.assertRegex(report, rf"always_deny\.tools\[{index}\]")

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
        good = ["~/project/notes/**", "/fake/abs/**", "src/*.py"]
        bad = ["!docs/**", "../x/**", "./docs/**", "docs/../x", "**", "*", "~/**", "/**", "**/*", "~other/x", "//x/y",
               "docs/", "C:\\fake\\x", "fake dir/**", "docs/[a]*", "docs/*.{py,md}", "naïve/**", "a**b/x"]
        result = self.gen(workspaces=["~/project", "/fake/root"], deny={"paths": good + bad})
        deny = permissions(result.out)["deny"]
        self.assertEqual(
            sorted(f"{tool}({p})" for tool in ("Read", "Edit") for p in (
                "~/project/notes/**", "//fake/abs/**", "~/project/src/*.py", "//fake/root/src/*.py")), deny)
        report = section(result.out, "COVERAGE REPORT")
        for index in range(len(good), len(good) + len(bad)):
            self.assertRegex(report, rf"always_deny\.paths\[{index}\]")
        self.assertEqual([], [e for e in deny if e.startswith("Write(") or "(*)" in e or "(**)" in e])

    def test_unsupported_roots_do_not_anchor_relative_selectors(self):
        result = self.gen(workspaces=["C:\\fake\\root", "~/fake dir", "rel dir"], deny={"paths": ["docs/**", "~/fixed/**"]})
        self.assertEqual(["Edit(~/fixed/**)", "Read(~/fixed/**)"], permissions(result.out)["deny"])
        report = section(result.out, "COVERAGE REPORT")
        for text in (r"workspaces\[0\]", r"workspaces\[1\]", r"workspaces\[2\]", r"always_deny\.paths\[0\]"):
            self.assertRegex(report, text)
        self.assertNotIn("fake dir", result.out)
        self.assertNotIn("rel dir", result.out)

    def test_report_gaps_and_advisory_categories(self):
        cats = {"fake_site": {"paths": ["site/**"], "tools": ["FakeTool"]}}
        result = self.gen(allow={"tools": ["FakeAllow"], "command_prefixes": [["fakecli"]]},
                          deny={"categories": ["payment"]}, cats=cats)
        report = section(result.out, "COVERAGE REPORT")
        self.assertRegex(report, r"always_allow\.tools\[0\]")
        self.assertRegex(report, r"always_deny\.categories\[0\]")
        self.assertRegex(report, r"dangerous_categories\[custom entry \d+\]\.matchers\.tools\[0\]")
        for cid in ("external_message", "payment"):
            self.assertRegex(report, rf"category {cid}: .*not enforced")
        for raw in ("fake_site", "FakeTool", "FakeAllow"):
            self.assertNotIn(raw, result.out + result.err, "custom IDs and raw values are never echoed")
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
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8")
        result = self.run_tool(GENERATE)
        self.assertEqual(0, result.rc, result)
        self.assertIn("Bash(fakedefault *)", permissions(result.out)["deny"])

    def test_config_that_names_settings_or_account_files_is_refused_before_opening(self):
        valid = config(deny={"command_prefixes": [[MARKER]]})
        for rel in (".claude/settings.json", ".claude/settings.local.json", ".claude.json", ".claude/.credentials.json"):
            holder = self.tmp / ("cfg_" + re.sub(r"\W", "_", rel))
            path = holder / rel
            path.parent.mkdir(parents=True)
            path.write_text(valid, encoding="utf-8")
            fifo = holder / "fifo" / rel
            fifo.parent.mkdir(parents=True)
            try:
                os.mkfifo(fifo)  # opening it would block forever; refusal must come first
            except (OSError, AttributeError, NotImplementedError):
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
        os.symlink(self.home / ".claude" / "settings.json", link)
        self.assert_clean_failure(self.run_tool(GENERATE, "--config", link))

    def test_config_path_traversal_is_rejected(self):
        (self.aux / "foo").mkdir()
        (self.aux / "config.toml").write_text(config(), encoding="utf-8")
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


class SandboxScopeReportTest(Base):
    """One consolidated report line flags final scoped allow entries that may widen sandbox access."""

    PREFIX = "WARNING: sandbox scope:"
    NETWORK = "may expand network access"
    WRITE = "may expand file write access"
    HOST = "fetch.example.com"
    PATH = "~/project/notes/**"

    def scope(self, **kw):
        result = self.gen(**kw)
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
                _, report, _ = self.scope(**kw)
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
            self.assertIn(str(Path(target) / SETTINGS_NAME), result.out)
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
        self.assertEqual(f'{{"fakeAccount": "{MARKER}_account"}}\n', (self.home / ".claude.json").read_text())
        self.assertNotIn(MARKER, result.out + result.err)

    def test_apply_creates_missing_directories(self):
        result = self.apply(self.tmp / "new" / "deeper")
        self.assertEqual(0, result.rc, result)
        self.assertTrue((self.tmp / "new" / "deeper" / SETTINGS_NAME).is_file())

    def test_overwrite_backs_up_differing_bytes_and_unchanged_is_noop(self):
        (self.target / SETTINGS_NAME).write_text("# previous fake\n")
        first = self.apply(deny={"command_prefixes": [["fakecli", "one"]]})
        self.assertEqual(0, first.rc, first)
        backups = [n for n in os.listdir(self.target) if n.endswith(".bak")]
        self.assertEqual(1, len(backups), backups)
        self.assertRegex(backups[0], re.escape(SETTINGS_NAME) + r"\.\d{8}T\d{12}Z(-\d+)?\.bak$")
        self.assertEqual("# previous fake\n", (self.target / backups[0]).read_text())
        self.assertNotIn("previous fake", first.out + first.err, "old bytes are never printed")
        self.assertEqual('{"fakekeep": true}\n', (self.target / "settings.json").read_text())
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
                (self.target / SETTINGS_NAME).write_text(existing)
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(I, "readback", return_value=b"tampered"):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = I.main(["--config", str(self.aux / "agent-permission.toml"), "--target-dir", str(self.target), "--apply"])
            self.assertEqual(1, rc)
            self.assertNotIn("verified", out.getvalue())
            self.assertRegex(err.getvalue(), r"FAILED|failed")
        self.assertEqual("# keep me\n", (self.target / SETTINGS_NAME).read_text(), "a failed backup must leave the target alone")

    def test_config_defaults_to_work_directory_file(self):
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            self.assert_clean_failure(self.run_tool(INSTALL, "--target-dir", self.target, *flags))
        self.assertEqual(before, tree(self.tmp), "an absent default config must write nothing")
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8")
        applied = self.run_tool(INSTALL, "--target-dir", self.target, "--apply")
        self.assertEqual(0, applied.rc, applied)
        self.assertIn("Bash(fakedefault *)", (self.target / SETTINGS_NAME).read_text())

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
        for phrase in ("only you run --apply", "settings.json", "permissions.allow", "permissions.ask", "permissions.deny"):
            self.assertIn(phrase, text)

    def test_unsafe_targets_are_refused_without_disclosure(self):
        self.cfg()
        real = self.tmp / "real_parent"
        (real / ".claude").mkdir(parents=True)
        victim = self.aux / "victim.txt"
        victim.write_text("do not touch\n")
        secret = self.aux / "secret_marker.txt"
        secret.write_text("secret_marker_content\n")
        try:
            os.symlink(real, self.tmp / "link_parent")
            os.symlink(real, self.tmp / "link_dir")
            os.symlink(victim, self.target / SETTINGS_NAME)
            hard = self.tmp / "hard"
            hard.mkdir()
            os.link(secret, hard / SETTINGS_NAME)
            fifo = self.tmp / "fifo"
            fifo.mkdir()
            os.mkfifo(fifo / SETTINGS_NAME)
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("links or fifos unsupported here; safety unverified")
        cases = [self.tmp / "link_dir", self.tmp / "link_parent" / ".claude", self.target, hard, fifo, victim,
                 self.tmp / "a" / ".." / "claude_dir"]
        for target in cases:
            for flags in ((), ("--apply",)):
                with self.subTest(target=target.name, flags=flags):
                    before = tree(self.tmp)
                    result = self.install("--target-dir", target, *flags)
                    self.assert_clean_failure(result, secret="secret_marker_content")
                    self.assertEqual(before, tree(self.tmp))
        self.assertEqual("do not touch\n", victim.read_text())

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions required")
    def test_readonly_directory_apply_fails_without_changes_or_success(self):
        self.cfg()
        (self.target / SETTINGS_NAME).write_text("# keep me\n")
        original_mode = stat.S_IMODE(self.target.stat().st_mode)
        try:
            os.chmod(self.target, 0o500)
            probe = self.target / "write_probe"
            try:
                probe.write_text("x")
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
        self.assertEqual("# keep me\n", (self.target / SETTINGS_NAME).read_text())
        self.assertEqual([], [n for n in os.listdir(self.target) if n.endswith(".bak")])

    def test_user_scope_uses_home_and_ignores_claude_config_dir(self):
        self.cfg()
        before = tree(self.home)
        result = self.install("--scope", "user")
        self.assertEqual(0, result.rc, result)
        self.assertIn(str(self.home / ".claude" / SETTINGS_NAME), result.out)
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
        self.assertIn(str(repo / ".claude" / SETTINGS_NAME), result.out)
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


class SourcePolicyTest(unittest.TestCase):
    """Static checks: standard library only, no network, no model or Claude CLI."""

    NETWORK = {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "telnetlib", "xmlrpc", "asyncio", "requests", "anthropic"}
    LOCAL = {"generate_codex", "install_codex", "generate_claude_code", "install_claude_code"}

    def test_tools_use_only_stdlib_shared_helpers_and_no_network(self):
        for path in (GENERATE, INSTALL):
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
                    Path(path).write_text(sample, encoding="utf-8")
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
                Path(path).write_text("Fake public English text.\n", encoding="utf-8")
            errors, _ = C.run(root)
        self.assertEqual([], [e for e in errors if any(e.startswith(rel + ":") for rel in self.ADDED)])


if __name__ == "__main__":
    unittest.main()
