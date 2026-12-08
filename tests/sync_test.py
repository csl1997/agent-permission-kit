#!/usr/bin/env python3
"""First-slice CLI tests for tools/sync.py (TDD: written before the implementation).

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). Every run is a subprocess with
HOME, USERPROFILE, CODEX_HOME and CLAUDE_CONFIG_DIR inside a temporary directory.

Contract: sync.py --config FILE [--target T[,T...]]...
  Targets: codex, claude_code (automated); antigravity, hermes (manual guides).
  Targets come from --target (repeatable, comma-separated), else from the
  top-level TOML array sync_targets. The shared parser validates the shape of
  sync_targets even when --target is given; the CLI only overrides its names.
  Output: "=== {target} ===" per target, then
  "Summary: N succeeded, N failed, N manual guides".
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("sync_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "tools" / "sync.py"
TEMPLATE = ROOT / "templates" / "agent-permission.example.toml"

CHOICES = ("codex", "claude_code", "antigravity", "hermes")
MANUAL = "Manual guide only; no files generated."
GUIDES = {"antigravity": "docs/adapters_antigravity.md", "hermes": "docs/adapters_hermes.md"}
BAD_SHAPES = {
    "not an array": 'sync_targets = "codex"',
    "non-string element": "sync_targets = [1]",
    "nested array": 'sync_targets = [["codex"]]',
    "duplicate": 'sync_targets = ["codex", "codex"]',
    "empty string": 'sync_targets = [""]',
}


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="apk-sync-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {
            "PATH": os.environ.get("PATH", ""), "PYTHONUTF8": "1",
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.tmp / "codex_home"),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude_home"),
        }

    def config(self, sync_targets=None):
        """Public example with a temporary workspace; sync_targets is a raw TOML line placed before the first table."""
        text = TEMPLATE.read_text(encoding="utf-8")
        workspace = '  "~/project",\n'
        self.assertEqual(1, text.count(workspace))
        text = text.replace(workspace, f'  "{self.tmp / "workspace"}",\n')
        if sync_targets is not None:
            self.assertEqual(1, text.count("\n[network]\n"))
            text = text.replace("\n[network]\n", f"\n{sync_targets}\n\n[network]\n")
        tomllib.loads(text)
        path = self.tmp / "agent-permission.toml"
        path.write_text(text, encoding="utf-8")

    def run_sync(self, *args):
        return subprocess.run([sys.executable, "-B", str(SYNC), "--config", str(self.tmp / "agent-permission.toml"), *args],
                              cwd=self.tmp, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)

    def assert_ok(self, proc, headings, counts):
        out = proc.stdout.decode()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(headings, re.findall(r"^=== (.+) ===$", out, re.M))
        self.assertEqual("Summary: {} succeeded, {} failed, {} manual guides".format(*counts), out.splitlines()[-1])

    def assert_rejected(self, proc, *mentions):
        """Non-zero exit with a diagnostic and nothing dispatched or written."""
        err = proc.stderr.decode()
        self.assertNotEqual(0, proc.returncode)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("===", proc.stdout.decode())
        self.assertNotIn("Summary:", proc.stdout.decode())
        for text in mentions:
            self.assertIn(text, err)
        self.assertEqual([], list(self.home.iterdir()))
        self.assertFalse((self.tmp / "codex_home").exists() or (self.tmp / "claude_home").exists())

    def test_toml_targets_run_in_listed_order(self):
        self.config('sync_targets = ["claude_code", "hermes", "codex"]')
        self.assert_ok(self.run_sync(), ["claude_code", "hermes", "codex"], (2, 0, 1))

    def test_manual_targets_name_guide_and_generate_nothing(self):
        self.config('sync_targets = ["antigravity", "hermes"]')
        proc = self.run_sync()
        self.assert_ok(proc, ["antigravity", "hermes"], (0, 0, 2))
        out = proc.stdout.decode()
        for target, guide in GUIDES.items():
            section = re.search(rf"^=== {target} ===\n(.*?)(?=^=== |^Summary: )", out, re.M | re.S).group(1)
            self.assertIn(MANUAL, section)
            self.assertIn(guide, section)
        self.assertEqual([], list(self.home.iterdir()))

    def test_cli_repeats_and_commas_dedupe_in_first_seen_order(self):
        self.config()
        proc = self.run_sync("--target", "codex,claude_code,codex", "--target", "claude_code", "--target", "hermes,codex")
        self.assert_ok(proc, ["codex", "claude_code", "hermes"], (2, 0, 1))

    def test_cli_overrides_unknown_but_well_formed_toml_names(self):
        self.config('sync_targets = ["bogus"]')
        self.assert_ok(self.run_sync("--target", "codex"), ["codex"], (1, 0, 0))

    def test_malformed_sync_targets_are_rejected_with_or_without_cli(self):
        for label, line in BAD_SHAPES.items():
            self.config(line)
            for args in ((), ("--target", "codex")):
                with self.subTest(label, args=args):
                    self.assert_rejected(self.run_sync(*args), "sync_targets")

    def test_unknown_names_fail_before_dispatch_and_list_choices(self):
        cases = {"toml": ('sync_targets = ["codex", "bogus"]', (), "bogus"),
                 "cli": (None, ("--target", "codex,claude-code"), "claude-code")}
        for label, (line, args, bad) in cases.items():
            self.config(line)
            with self.subTest(label):
                self.assert_rejected(self.run_sync(*args), bad, *CHOICES)

    def test_no_targets_advise_cli_and_toml_key(self):
        for label, line in {"missing": None, "empty": "sync_targets = []", "[sync] table is ignored": '[sync]\ntargets = ["codex"]'}.items():
            self.config(line)
            with self.subTest(label):
                self.assert_rejected(self.run_sync(), "--target", "sync_targets")


if __name__ == "__main__":
    unittest.main()
