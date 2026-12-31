#!/usr/bin/env python3
"""CLI regression tests for the short default coverage report and --verbose (R5a).

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). Reuses the scratch fixtures of
generate_codex_test and generate_claude_code_test (one physically resolved
temporary directory per test, fake HOME, fake TOML); their tests are not
inherited. The CLI matrix exercises generator and installer main functions
and real child processes in preview and apply. The default report replaces the advisory list with one summary line;
--verbose restores the full report. Warnings, configuration output and written
bytes are identical in both modes.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("report_summary_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import json
import re
import shutil
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import generate_codex_test as CT  # noqa: E402  (module only: its test classes are not imported)
import generate_claude_code_test as CC  # noqa: E402  (module only: its test classes are not imported)
import generate_codex as GX  # noqa: E402
import generate_claude_code as GL  # noqa: E402

config, section, tree, rules_in, permissions = CT.config, CT.section, CT.tree, CT.rules_in, CC.permissions
SUMMARY = re.compile(
    r"summary: (\d+) (?:command rule\(s\) and (\d+) TOML setting\(s\)|permission entry|permission entries) emitted "
    r"\(in the generated config only; active runtime rules not verified\); (?:(\d+) requested item\(s\) not emitted "
    r"\(untranslatable, report-only or dropped by the mode; see the lines above\); )?(\d+) 'not translated:' "
    r"diagnostic\(s\) \(other omissions are shown in their own lines\); (\d+) advisory note\(s\) hidden \(rerun with "
    r"--verbose for the full list\)")
# Fake selectors that produce gaps, conflicts, warnings, categories, network and learned lines on both platforms.
RICH = dict(
    domains=["api.example.com"],
    allow={"command_prefixes": [["python3"], ["git", "push"], ["fakecli"]], "paths": ["fake/dir/**"],
           "tools": ["FakeTool"], "categories": ["fake_cat"], "domains": ["docs.example.com"]},
    deny={"command_prefixes": [["fakecli", "wipe"]], "paths": ["secret/**"], "tools": ["mcp__fake"]},
    cats={"fake_deploy": {"command_prefixes": [["fakedeploy"]], "paths": ["deploy/**"]}},
    tail=CT.learned("fakelearned"),
)
# (TOML mode, --autonomy) variants exercised on every tool.
VARIANTS = (("normal", False), ("strict", False), ("full", False), ("normal", True), ("full", True), ("strict", True))


def advisory(report):
    return [l for l in report.splitlines() if l.startswith("advisory:")]


def bare(**kw):
    """The fake config without any dangerous_categories table, so no built-in command prefix is emitted."""
    return re.sub(r"^\[dangerous_categories\.[^\]\n]+\]\ndescription = .*\nmatchers = .*\n", "", config(**kw), flags=re.M)


def leaves(table):
    """Every leaf assignment of a parsed TOML table."""
    return sum(leaves(v) if isinstance(v, dict) else 1 for v in table.values())


class Shared:
    """Checks run for both platforms; hooks are defined by the concrete classes."""

    def write(self, mode):
        self.cfg(mode=mode, **RICH)

    def pair(self, script, *args):
        """(default run, --verbose run) of one tool with identical arguments.

        The default run is checked for advisory lines before --verbose is even tried, so a tool without the
        short report fails here on its default behaviour rather than on an unknown flag."""
        default = self.run_tool(script, "--config", self.aux / "agent-permission.toml", *args)
        self.assertEqual(0, default.rc, default)
        self.assertEqual([], advisory(section(default.out, "COVERAGE REPORT")), default.out)
        verbose = self.run_tool(script, "--config", self.aux / "agent-permission.toml", *args, "--verbose")
        self.assertEqual(0, verbose.rc, verbose)
        return default, verbose

    def assert_pair(self, default, verbose, mode, autonomy, config_titles):
        brief, full = section(default.out, "COVERAGE REPORT"), section(verbose.out, "COVERAGE REPORT")
        expected = ["advisory: " + g for g in self.advisories(mode, autonomy)]
        # Verbose keeps the full advisory list, exactly as before.
        self.assertEqual(expected, advisory(full), full)
        # Default keeps every other line unchanged and in order, and adds one summary line instead of the list.
        self.assertEqual([], advisory(brief), brief)
        for gap in self.advisories(mode, autonomy):
            self.assertNotIn(gap, default.out)
        kept = [l for l in full.splitlines() if not l.startswith("advisory:")]
        lines = brief.splitlines()
        self.assertEqual(kept, lines[:-1], brief)
        found = SUMMARY.fullmatch(lines[-1])
        self.assertIsNotNone(found, lines[-1])
        self.assertEqual(1, sum(1 for l in lines if l.startswith("summary:")))
        untranslated = sum(1 for l in full.splitlines() if l.startswith("not translated:"))
        # Codex adds its TOML setting count and Claude Code its requested-item count; each is None on the other.
        self.assertEqual((self.translated(default.out), self.settings(default.out),
                          self.omitted(default.out, mode, autonomy),
                          untranslated, len(expected)),
                         tuple(None if g is None else int(g) for g in found.groups()), lines[-1])
        self.assertGreater(untranslated, 0, "the fake config must have untranslated items")
        self.assertLess(len(lines), len(full.splitlines()))
        # Warnings (WARNING, conflict, not translated, mode and autonomy lines) and stderr stay identical.
        for prefix in ("WARNING:", "conflict", "not translated:", "mode:", "autonomy:", "category "):
            self.assertEqual([l for l in full.splitlines() if l.startswith(prefix)],
                             [l for l in lines if l.startswith(prefix)], prefix)
        self.assertEqual(verbose.err, default.err)
        # Everything outside the report (configuration blocks, diffs, install lines) is byte-identical.
        for title in config_titles:
            self.assertIsNotNone(section(default.out, title), title)
            self.assertEqual(section(verbose.out, title), section(default.out, title), title)
        strip = lambda out: out.replace(section(out, "COVERAGE REPORT"), "")
        self.assertEqual(strip(verbose.out), strip(default.out))

    def test_generator_default_summary_and_verbose_detail(self):
        for mode, autonomy in VARIANTS:
            with self.subTest(mode=mode, autonomy=autonomy):
                self.write(mode)
                flags = ("--autonomy",) if autonomy else ()
                default, verbose = self.pair(self.GEN, *flags)
                self.assert_pair(default, verbose, mode, autonomy, self.GEN_BLOCKS)

    def test_installer_preview_default_summary_and_verbose_detail(self):
        for mode, autonomy in VARIANTS:
            with self.subTest(mode=mode, autonomy=autonomy):
                self.write(mode)
                flags = ("--autonomy",) if autonomy else ()
                before = tree(self.tmp)
                default, verbose = self.pair(self.INSTALL, "--target-dir", self.target, *flags)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                self.assertIn("PREVIEW", default.out)
                self.assert_pair(default, verbose, mode, autonomy, self.install_blocks(autonomy))

    def test_installer_apply_writes_identical_bytes_in_both_modes(self):
        for mode, autonomy in VARIANTS:
            with self.subTest(mode=mode, autonomy=autonomy):
                self.write(mode)
                flags = ("--autonomy",) if autonomy else ()
                runs, trees = [], []
                for extra in ((), ("--verbose",)):
                    # The same destination path both times, so path-dependent output is comparable byte for byte.
                    shutil.rmtree(self.target, ignore_errors=True)
                    run = self.run_tool(self.INSTALL, "--config", self.aux / "agent-permission.toml",
                                        "--target-dir", self.target, *flags, "--apply", *extra)
                    self.assertEqual(0, run.rc, run)
                    self.assertIn("verified: byte-for-byte readback matches", run.out)
                    runs.append(run)
                    trees.append(tree(self.target))
                self.assertEqual(trees[0], trees[1], "written bytes do not depend on --verbose")
                self.assertTrue(trees[0])
                self.assert_pair(*runs, mode, autonomy, self.install_blocks(autonomy))


class CodexReportTest(Shared, CT.Base):
    GEN, INSTALL = CT.GENERATE, CT.INSTALL
    GEN_BLOCKS = ("RULES", "TOML SNIPPET")

    def advisories(self, mode, autonomy):
        return GX.FIXED_GAPS

    def install_blocks(self, autonomy):
        return ("DIFF", "TOML SNIPPET", *(("CONFIG DIFF",) if autonomy else ()))

    def translated(self, out):
        # The installer prints no RULES block; its emitted rules are the added lines of a diff against nothing.
        text = section(out, "RULES")
        if text is None:
            text = "\n".join(l[1:] for l in section(out, "DIFF").splitlines() if l.startswith("+prefix_rule("))
        return len(rules_in(text))

    def settings(self, out):
        # Independent of the generator's line count: every leaf assignment of the parsed snippet.
        return leaves(tomllib.loads(section(out, "TOML SNIPPET")))

    def omitted(self, out, mode, autonomy):
        return None  # Codex reports only its literal 'not translated:' diagnostics, not a total of omissions

    def test_summary_counts_toml_settings_without_command_rules(self):
        self.real_cli = True
        # Normal mode, no command prefix anywhere: the emitted config is only the TOML snippet.
        hosts = ("allow.example.com", "deny.example.com")
        self.cfg(bare(workspaces=["~/fakews"], allow={"domains": [hosts[0]]}, deny={"domains": [hosts[1]]}))
        before = tree(self.tmp)
        for script, args in ((self.GEN, ()), (self.INSTALL, ("--target-dir", self.target))):
            with self.subTest(script=script.name):
                default, verbose = self.pair(script, *args)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                snippet = tomllib.loads(section(default.out, "TOML SNIPPET"))
                profile = snippet["permissions"]["agent_permission_kit"]
                self.assertEqual({"~/fakews": True}, profile["workspace_roots"])
                self.assertEqual({hosts[0]: "allow", hosts[1]: "deny"}, profile["network"]["domains"])
                # Support keys (default_permissions, features, extends, network.enabled) count as well.
                self.assertEqual(7, leaves(snippet), snippet)
                summary = section(default.out, "COVERAGE REPORT").splitlines()[-1]
                self.assertRegex(summary, r"^summary: 0 command rule\(s\) and 7 TOML setting\(s\) emitted ")
                self.assertNotIn("summary:", section(verbose.out, "COVERAGE REPORT"))


class ClaudeCodeReportTest(Shared, CC.Base):
    GEN, INSTALL = CC.GENERATE, CC.INSTALL
    GEN_BLOCKS = ("JSON SNIPPET",)

    def advisories(self, mode, autonomy):
        return GL.fixed_gaps(mode, autonomy)

    def install_blocks(self, autonomy):
        return ("JSON SNIPPET",)

    def translated(self, out):
        return sum(len(permissions(out)[key]) for key in CC.LISTS)

    def settings(self, out):
        return None

    # Requested items of RICH that produce no entry, by (mode, --autonomy): always_allow.categories[0] and the
    # bare server name always_deny.tools[0] (untranslatable), learned_rules[0], and network.allowed_domains[0]
    # except under --autonomy normal; full also drops fake_deploy's two matchers, and --autonomy full the six
    # translatable always_allow selectors. Built-in category prefixes are protections, not requests.
    OMITTED = {("normal", False): 4, ("strict", False): 4, ("full", False): 6,
               ("normal", True): 3, ("full", True): 12, ("strict", True): 4}

    def omitted(self, out, mode, autonomy):
        domain = RICH["domains"][0]
        if (mode, autonomy) == ("normal", True):
            # Negative control: the domain is emitted here, so it is not counted.
            self.assertEqual([domain, *RICH["allow"]["domains"]],
                             json.loads(section(out, "JSON SNIPPET"))["sandbox"]["network"]["allowedDomains"])
        else:
            self.assertNotIn(domain, section(out, "JSON SNIPPET"))
        return self.OMITTED[(mode, autonomy)]

    def test_summary_counts_report_only_items_not_emitted(self):
        # Two report-only domains and two report-only learned rules; nothing else is left untranslated. The
        # root-relative deny selector puts the workspace root to use, so the root is not counted either.
        values = ("net1.example.com", "net2.example.com", "fakelearnone", "fakelearntwo")
        self.cfg(bare(domains=values[:2], deny={"paths": ["docs/**"]},
                      tail=CC.learned(values[2]) + CC.learned(values[3])))
        before = tree(self.tmp)
        for script, args in ((self.GEN, ()), (self.INSTALL, ("--target-dir", self.target))):
            with self.subTest(script=script.name):
                default, verbose = self.pair(script, *args)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                for run in (default, verbose):
                    report, snippet = section(run.out, "COVERAGE REPORT"), section(run.out, "JSON SNIPPET")
                    self.assertEqual([], [l for l in report.splitlines() if l.startswith("not translated:")], report)
                    for value in values:
                        self.assertNotIn(value, report)
                        self.assertNotIn(value, snippet)
                summary = section(default.out, "COVERAGE REPORT").splitlines()[-1]
                self.assertRegex(summary, r"^summary: .*\b4 requested item\(s\) not emitted\b")
                self.assertNotIn("summary:", section(verbose.out, "COVERAGE REPORT"))

    def summary(self, run):
        return section(run.out, "COVERAGE REPORT").splitlines()[-1]

    def test_summary_counts_a_workspace_root_that_no_entry_uses(self):
        # normal, no --autonomy, no root-relative selector: the root anchors nothing, so nothing is generated for
        # it. The summary must say so instead of reporting 0 requested items not emitted.
        for script, args in ((self.GEN, ()), (self.INSTALL, ("--target-dir", self.target))):
            with self.subTest(script=script.name, case="unused root"):
                self.cfg(bare(workspaces=["~/fakews"]))
                default, verbose = self.pair(script, *args)
                self.assertRegex(self.summary(default), r"\b1 requested item\(s\) not emitted\b")
                for run in (default, verbose):
                    report = section(run.out, "COVERAGE REPORT")
                    self.assertRegex(report, r"workspaces\[0\]: not used by any generated entry or key")
                    self.assertNotIn("fakews", section(run.out, "JSON SNIPPET"))
            # Usage is decided by where entries come from, not by text that happens to contain the root path.
            with self.subTest(script=script.name, case="nested root and absolute selector"):
                self.cfg(bare(workspaces=["/opt/project", "/srv/opt/project"],
                              deny={"paths": ["/srv/opt/project/docs/**"]}))
                default, verbose = self.pair(script, *args)
                self.assertRegex(self.summary(default), r"\b2 requested item\(s\) not emitted\b")
                report = section(default.out, "COVERAGE REPORT")
                for i in (0, 1):
                    self.assertRegex(report, rf"workspaces\[{i}\]: not used by any generated entry or key")
            with self.subTest(script=script.name, case="command prefix that contains the root path"):
                self.cfg(bare(workspaces=["/opt/project"], deny={"command_prefixes": [["/opt/project/bin/check"]]}))
                default, verbose = self.pair(script, *args)
                self.assertRegex(self.summary(default), r"\b1 requested item\(s\) not emitted\b")
                self.assertIn("Bash(/opt/project/bin/check *)", section(default.out, "JSON SNIPPET"))
                self.assertRegex(section(default.out, "COVERAGE REPORT"),
                                 r"workspaces\[0\]: not used by any generated entry or key")
            # Controls: the same root is counted as used when a root-relative selector or --autonomy normal uses it.
            with self.subTest(script=script.name, case="root-relative selector"):
                self.cfg(bare(workspaces=["~/fakews"], deny={"paths": ["docs/**"]}))
                default, verbose = self.pair(script, *args)
                self.assertRegex(self.summary(default), r"\b0 requested item\(s\) not emitted\b")
                self.assertNotIn("not used by any generated entry", section(default.out, "COVERAGE REPORT"))
                self.assertIn("~/fakews/docs/**", section(default.out, "JSON SNIPPET"))
            with self.subTest(script=script.name, case="--autonomy normal"):
                self.cfg(bare(workspaces=["~/fakews"]))
                default, verbose = self.pair(script, *args, "--autonomy")
                self.assertRegex(self.summary(default), r"\b0 requested item\(s\) not emitted\b")
                self.assertNotIn("not used by any generated entry", section(default.out, "COVERAGE REPORT"))
                self.assertIn("~/fakews", section(default.out, "JSON SNIPPET"))


if __name__ == "__main__":
    unittest.main()
