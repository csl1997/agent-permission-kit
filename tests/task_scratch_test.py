"""Scratch cleanup only ever operates on disposable test fixtures."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

if __package__:
    from .cli_runner import symlink
else:
    from cli_runner import symlink

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import codex_rule_check as check  # noqa: E402
from task_scratch import C, ScratchChanged, TaskScratch  # noqa: E402


class ScratchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.existing = self.root / "preexisting.tmp"
        self.existing.write_bytes(b"existing")

    def test_only_own_unmodified_copies_are_removed(self):
        with TaskScratch(self.root) as scratch:
            one = scratch.write_disposable(b"test")
            two = scratch.write_disposable(b"test")
            self.assertNotEqual(one, two)
            self.assertEqual(b"test", one.read_bytes())
            if os.name == "posix":
                self.assertEqual(0, scratch.path.stat().st_mode & 0o077)
            with self.assertRaises(ValueError):
                scratch.write_disposable(self.existing)
        self.assertFalse(scratch.retained)
        self.assertFalse(scratch.path.exists())
        self.assertEqual(b"existing", self.existing.read_bytes())
        with self.assertRaises(RuntimeError):
            scratch.write_disposable(b"late")
        with self.assertRaises(RuntimeError):
            with scratch:
                self.fail()

    def test_task_data_copies_cannot_adopt_an_existing_name(self):
        with TaskScratch(self.root) as scratch:
            for suffix in (".txt", ".json", ".csv"):
                path = scratch.write_disposable(b"fixture", suffix=suffix)
                self.assertEqual(suffix, path.suffix)
                self.assertEqual(scratch.path, path.parent)
            for invalid in ("", ".py", "../preexisting.tmp", "/outside", ".json/../a.txt", None):
                with self.assertRaises(ValueError):
                    scratch.write_disposable(b"fixture", suffix=invalid)
        self.assertEqual([self.existing], list(self.root.iterdir()))

    def test_retention_request_covers_whole_batch(self):
        with TaskScratch(self.root) as scratch:
            path = scratch.write_disposable(b"pending")
            scratch.keep()
        self.assertTrue(scratch.retained)
        self.assertEqual(b"pending", path.read_bytes())

    def test_ambiguity_preserves_the_entire_batch(self):
        for case in ("edited", "replaced", "missing", "deliverable", "directory", "hardlink", "symlink"):
            with self.subTest(case=case):
                if case == "symlink":
                    symlink(self.root / "link", self.existing)
                with self.assertRaises(ScratchChanged), TaskScratch(self.root) as scratch:
                    first = scratch.write_disposable(b"unchanged")
                    second = scratch.write_disposable(b"copy")
                    if case == "edited":
                        second.write_bytes(b"edit")
                    elif case == "replaced":
                        new = self.root / "other"
                        new.write_bytes(b"copy")
                        new.replace(second)
                    elif case == "missing":
                        second.rename(self.root / "moved")
                    elif case == "deliverable":
                        (scratch.path / "report.md").write_bytes(b"deliverable")
                    elif case == "directory":
                        (scratch.path / "extra").mkdir()
                    elif case == "hardlink":
                        os.link(second, self.root / "retained")
                    else:
                        second.rename(self.root / "previous")
                        (self.root / "link").rename(second)
                self.assertTrue(scratch.retained)
                self.assertEqual(b"unchanged", first.read_bytes())
                self.assertEqual(b"existing", self.existing.read_bytes())
                if case != "missing":
                    self.assertTrue(second.exists())
                if case == "deliverable":
                    self.assertTrue((scratch.path / "report.md").exists())

    def test_directory_redirection_and_linked_parent_are_refused(self):
        other = self.root / "outside"
        other.mkdir()
        symlink(self.root / "link", other, target_is_directory=True)
        with self.assertRaises(ScratchChanged), TaskScratch(self.root) as scratch:
            copy = scratch.write_disposable(b"copy")
            (other / copy.name).write_bytes(b"valuable")
            scratch.path.rename(self.root / "original")
            (self.root / "link").rename(scratch.path)
        self.assertEqual(b"valuable", (other / copy.name).read_bytes())
        self.assertEqual(b"copy", (self.root / "original" / copy.name).read_bytes())
        with self.assertRaises(C.Failure), TaskScratch(scratch.path):
            self.fail()

    def test_comparison_discards_results_if_copies_are_modified(self):
        changed = []

        def edit(binary, paths, *args):
            if not paths:
                return check.UNMATCHED
            paths[0].write_bytes(b"changed")
            changed.append(paths[0])
            return "allow"

        command = ("git", "push")
        with (mock.patch.object(check.shutil, "which", return_value="codex"),
              mock.patch.object(check.tempfile, "tempdir", str(self.root)),
              mock.patch.object(check, "decision", side_effect=edit)):
            view = check.compare((("project", self.root),), self.root / "new.rules",
                                 b"candidate", [command]).views[0]
        self.assertEqual((("codex", "scratch"),), view.errors)
        self.assertEqual((check.Row(command, "Unknown", "Unknown"),), view.rows)
        self.assertEqual(b"changed", changed[0].read_bytes())

    def test_subprocess_output_is_never_recursively_removed(self):
        files = []

        def output(*args, cwd, env, **kwargs):
            self.assertEqual(Path(env["CODEX_HOME"]), cwd)
            report = cwd / "other" / "report.md"
            report.parent.mkdir()
            report.write_bytes(b"keep")
            files.extend((report, *cwd.glob("*.rules")))
            return mock.Mock(stdout=b'{"decision":"prompt"}')

        with (mock.patch.object(check.shutil, "which", return_value="codex"),
              mock.patch.object(check.tempfile, "tempdir", str(self.root)),
              mock.patch.object(check.subprocess, "run", side_effect=output)):
            view = check.compare((("project", self.root),), self.root / "new.rules",
                                 b"candidate", [("git", "push")]).views[0]
        self.assertEqual((("codex", "scratch"),), view.errors)
        self.assertEqual([b"keep", b"candidate"], [p.read_bytes() for p in files])
