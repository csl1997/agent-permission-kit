#!/usr/bin/env python3
"""CLI regression tests for the short default coverage report and --verbose (R5a).

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). Reuses the scratch fixtures of
generate_codex_test and generate_claude_code_test (one physically resolved
temporary directory per test, fake HOME, fake TOML); their tests are not
inherited. Every run is a subprocess of a generator or installer, in preview
and apply. The default report replaces the advisory list with one summary line;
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
    r"summary: (\d+) (?:command rule\(s\)|permission entry|permission entries) emitted \(in the generated config "
    r"only; active runtime rules not verified\); (\d+) 'not translated:' diagnostic\(s\) \(other omissions are "
    r"shown in their own lines\); (\d+) advisory note\(s\) hidden \(rerun with --verbose for the full list\)")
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
        self.assertEqual((self.translated(default.out), untranslated, len(expected)),
                         tuple(map(int, found.groups())), lines[-1])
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


class ClaudeCodeReportTest(Shared, CC.Base):
    GEN, INSTALL = CC.GENERATE, CC.INSTALL
    GEN_BLOCKS = ("JSON SNIPPET",)

    def advisories(self, mode, autonomy):
        return GL.fixed_gaps(mode, autonomy)

    def install_blocks(self, autonomy):
        return ("JSON SNIPPET",)

    def translated(self, out):
        return sum(len(permissions(out)[key]) for key in CC.LISTS)


if __name__ == "__main__":
    unittest.main()
