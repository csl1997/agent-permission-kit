"""Exercise the actual JSON hook in disposable Git repositories. Never run a deletion."""

from contextlib import chdir, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

if __package__:
    from .cli_runner import isolated_env, run_cli
else:
    from cli_runner import isolated_env, run_cli

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import codex_temp_gate as gate  # noqa: E402

SCRIPT = str(TOOLS / "codex_temp_gate.py")
ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


class UnsupportedPlatformTest(unittest.TestCase):
    def test_no_hook_or_preview_on_windows(self):
        with (mock.patch.object(gate, "os", mock.Mock()), redirect_stdout(io.StringIO()) as output,
              mock.patch.object(gate.C, "clean_path") as inspect):
            gate.os.name = "nt"
            for action in ("--preview", "--hook"):
                with mock.patch.object(sys, "argv", [SCRIPT, action, "--config", "policy.toml"]):
                    gate.main()
            inspect.assert_not_called()
            self.assertEqual("", output.getvalue())


@unittest.skipUnless(os.name == "posix", "POSIX shell hook")
class TempGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "example repo"
        self.home = self.base / "home"
        self.repo.mkdir()
        self.home.mkdir()
        self.env = isolated_env(dict(HOME=str(self.home), PATH=os.defpath, TMPDIR=str(self.base),
                        CODEX_HOME=str(self.home / "codex"), GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CEILING_DIRECTORIES=str(self.base)))
        self.git("init", "-q")
        self.config = self.repo / "agent-permission.toml"
        self.configure()
        self.file("scratch/a.tmp")
        self.file("src/keep.txt")
        self.args = ["--hook", "--config", str(self.config)]

    def git(self, *args):
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=self.repo, env=self.env, capture_output=True, check=True).stdout.strip()

    def file(self, name):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        return path

    def configure(self, patterns=("scratch/**",), roots=(".",), extra=""):
        self.config.write_text('mode = "normal"\nworkspaces = ' + json.dumps(roots) +
                               '\ntemp_file_patterns = ' + json.dumps(patterns) + '\n' + extra, encoding="utf-8", newline="\n")

    def event(self, cmd="rm scratch/a.tmp", **fields):
        return json.dumps({**dict(hook_event_name="PermissionRequest", tool_name="Bash",
                                  cwd=str(self.repo), tool_input={"command": cmd}), **fields})

    def invoke(self, raw="", args=None, cwd=None):
        handler = signal.getsignal(signal.SIGALRM)
        if (args is not None or getattr(self, "real_cli", False) or any(signal.getitimer(signal.ITIMER_REAL))
                or handler is None or threading.current_thread() is not threading.main_thread()):
            result = subprocess.run([sys.executable, "-I", "-B", SCRIPT, *(self.args if args is None else args)],
                                    cwd=cwd or self.repo, env=self.env, text=True, input=raw,
                                    capture_output=True, timeout=6, encoding="utf-8")
        else:
            # main arms a real deadline and may leave it running on refusal.
            try:
                result = run_cli(SCRIPT, *self.args, cwd=cwd or self.repo, env=self.env, text=True, stdin=raw)
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, handler)
        self.assertEqual((0, ""), (result.returncode, result.stderr))
        return result.stdout

    def allow(self, command, **kw):
        self.assertEqual(json.loads(self.invoke(self.event(command, **kw))), ALLOW)

    def abstain(self, *commands):
        for cmd in commands:
            with self.subTest(cmd=cmd):
                self.assertEqual("", self.invoke(self.event(cmd)))

    def test_owner_area_requires_no_creation_record_and_hook_never_deletes(self):
        self.real_cli = True
        self.file(".apk-tmp/a.txt")
        self.configure(["scratch/**", ".apk-tmp/**"])
        for cmd in ("rm scratch/a.tmp", "rm -f -- ./scratch/a.tmp .apk-tmp/a.txt",
                    "unlink scratch/a.tmp", "rm -- scratch/a.tmp"):
            self.allow(cmd)
        self.assertEqual((self.repo / "scratch/a.tmp").read_bytes(), b"fixture")
        self.assertTrue((self.repo / ".apk-tmp/a.txt").exists())
        self.assertFalse((self.home / "codex").exists())

    def test_preview_is_opt_in_and_round_trips_without_installing(self):
        self.real_cli = True
        cfg = self.home / "agent-permission.toml"
        self.assertEqual("", self.invoke(self.event(), args=[]))
        self.assertEqual("", self.invoke(self.event(), args=["--hook"]))
        self.assertEqual("", self.invoke(self.event(), args=["--apply", "--config", str(cfg)]))
        preview = json.loads(self.invoke(args=["--preview", "--config", str(cfg)]))
        self.assertFalse(cfg.exists())
        self.assertFalse((self.repo / ".codex").exists())
        rule, = preview["hooks"]["PermissionRequest"]
        self.assertEqual(rule["matcher"], "^Bash$")
        entry, = rule["hooks"]
        self.assertEqual(shlex.split(entry["command"]),
                         [sys.executable, "-I", "-B", SCRIPT, "--hook", "--config", str(cfg)])
        self.config = cfg
        self.configure(roots=[str(self.repo)])
        self.args[-1] = str(cfg)
        self.allow("rm scratch/a.tmp")

    def test_subdirectory_and_explicit_workspace(self):
        sub = self.repo / "scratch"
        self.assertEqual(json.loads(self.invoke(self.event("rm a.tmp", cwd=str(sub)), cwd=sub)), ALLOW)
        self.assertEqual(self.invoke(self.event(cwd=str(sub))), "")
        self.configure(roots=[str(self.home)])
        self.abstain("rm scratch/a.tmp")

    def test_wrong_tool_escalation_and_malformed_requests(self):
        cmd = "rm scratch/a.tmp"
        for changes in (dict(tool_name="apply_patch"), dict(hook_event_name="PreToolUse"),
                        dict(permission_mode="bypassPermissions"), dict(sandbox_permissions="require_escalated"),
                        dict(tool_input=None), dict(tool_input={}), dict(cwd="."), dict(cwd=None)):
            self.assertEqual("", self.invoke(self.event(**changes)))
        for field in (dict(description=["invalid"]), dict(sandbox_permissions="require_escalated"),
                      dict(workdir=str(self.base)), dict(justification="test"), dict(prefix_rule=["rm"])):
            self.assertEqual("", self.invoke(self.event(tool_input={"command": cmd, **field})))
        for raw in ("", "[]", "{", "x" * 65537, self.event()[:-1] + ', "tool_name": "Bash"}'):
            self.assertEqual("", self.invoke(raw))

    def test_desktop_event_and_optional_metadata(self):
        cmd = "rm scratch/a.tmp"
        self.allow(cmd, permission_mode="default", session_id="placeholder", turn_id="turn",
                   model="fixture", transcript_path=None)
        for mode in ("default", "on-request"):
            self.allow(cmd, permission_mode=mode, timestamp=123, client_metadata={"version": 1},
                       tool_input=dict(command=cmd, description="Clean disposable input", timeout=10, workdir=None))
        for fields in (dict(permission_mode="other"), dict(permission_mode="bypassPermissions"),
                       dict(prefix_rule=["rm"]), dict(additional_permissions={}), dict(tool_target_is_remote=True)):
            self.assertEqual("", self.invoke(self.event(**fields)))
        self.assertEqual("", self.invoke(self.event(tool_input=dict(command=cmd, description="Cleanup",
                                                                   justification="approval"))))

    def test_directory_aliases_apply_only_to_execution_context(self):
        alias = self.base / "alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        cmd = "rm scratch/a.tmp"
        self.allow(cmd, cwd=str(alias), tool_input=dict(command=cmd, workdir=str(alias)))
        for other in (".", str(self.home), str(self.base / "missing")):
            self.assertEqual("", self.invoke(self.event(tool_input=dict(command=cmd, workdir=other))))
        (self.repo / "scratch/link").symlink_to(self.repo / "scratch", target_is_directory=True)
        self.abstain("rm scratch/link/a.tmp", "rm -rf scratch/link/")

    def test_separate_flags_and_directory_slash(self):
        self.configure([".apk-tmp/**"])
        self.file(".apk-tmp/run/a.tmp")
        (self.repo / ".apk-tmp/empty").mkdir()
        for flag in ("-r -f", "-f -r", "-rf", "-r -f --"):
            self.allow(f"rm {flag} .apk-tmp/run/")
        self.allow("rmdir .apk-tmp/empty/")
        self.abstain("rm -r -i .apk-tmp/run/", "rm -rf .apk-tmp/run//", "rm -rf .apk-tmp/run/a.tmp/",
                     "rm -r -- -f .apk-tmp/run/", "unlink .apk-tmp/run/a.tmp/", "rm -f .apk-tmp/run/")

    def test_deepest_workspace_wins_without_accessing_inactive_roots(self):
        roots = [str(self.base), str(self.base / "absent"), str(self.repo)]
        for order in (roots, roots[::-1]):
            self.configure(roots=order)
            self.allow("rm scratch/a.tmp")
            self.configure(["scratch/**"], roots=[str(self.repo), str(self.repo / "scratch")])
            sub = self.repo / "scratch"
            self.assertEqual("", self.invoke(self.event("rm a.tmp", cwd=str(sub)), cwd=sub))

    def test_only_relevant_tool_and_path_selectors_block(self):
        for section in ("always_deny", "dangerous_categories.external_message.matchers",
                        "dangerous_categories.payment.matchers"):
            self.configure(extra=f'[{section}]\ntools=["mcp__mail__*", "mcp__payments__*"]\npaths=["src/**"]')
            self.allow("rm scratch/a.tmp")
            for tool in ("Bash", "Ba*", "*"):
                self.configure(extra=f'[{section}]\ntools=["{tool}"]')
                self.abstain("rm scratch/a.tmp")
            for pattern in ("scratch/*.tmp", "**/a.tmp", "scratch", str(self.repo / "scratch/a.tmp")):
                self.configure(extra=f'[{section}]\npaths=[{json.dumps(pattern)}]')
                self.abstain("rm scratch/a.tmp")

    def test_protected_descendant_vetoes_recursive_cleanup(self):
        self.configure([".apk-tmp/**"], extra='[always_deny]\npaths=[".apk-tmp/**/keep.txt"]')
        self.file(".apk-tmp/run/a.tmp")
        self.file(".apk-tmp/run/keep.txt")
        self.file(".apk-tmp/keep.txt")
        self.file(".apk-tmp/run/notkeep.txt")
        self.allow("rm .apk-tmp/run/a.tmp")
        self.allow("rm .apk-tmp/run/notkeep.txt")
        self.abstain("rm .apk-tmp/keep.txt", "rm -r -f .apk-tmp/run/", "rm .apk-tmp/run/a.tmp .apk-tmp/run/keep.txt")

    def test_nonliteral_or_non_deletion_commands(self):
        self.abstain("python scratch/a.tmp", "bash -c 'rm scratch/a.tmp'", "git push",
                     "sudo rm scratch/a.tmp", "git rm scratch/a.tmp", "rm", "rm -f", "rm --",
                     "rm -i scratch/a.tmp", "rm -R scratch/a.tmp", "rmdir -p scratch/a.tmp",
                     "rm scratch/a.tmp -f", "rm scratch/*", "rm scratch/a.?mp",
                     "rm scratch/a.tmp; echo end", "rm scratch/a.tmp\nunlink scratch/a.tmp",
                     "rm scratch/a.tmp | cat", "rm scratch/a.tmp >/dev/null", "rm $(echo scratch/a.tmp)",
                     "rm `echo scratch/a.tmp`", "rm $FILE", "rm 'scratch/a.tmp'", "rm scratch/{a,b}.tmp")

    def test_only_strict_descendants_and_compatible_types(self):
        (self.repo / "scratch/empty").mkdir()
        self.allow("rmdir scratch/empty")
        self.abstain("rm scratch", "rm -rf scratch", "rm scratch/empty", "unlink scratch/empty",
                     "rmdir scratch/a.tmp", "rm -f scratch/missing", "rm scratch/../scratch/a.tmp",
                     "rm src/keep.txt", "rm scratch/a.tmp src/keep.txt", "rm scratch/a.tmp scratch/a.tmp",
                     "unlink scratch/a.tmp scratch/a.tmp", "rm -rf .", "rm ./scratch//a.tmp")

    def test_no_implicit_or_unbounded_patterns(self):
        for patterns in ([], "scratch/**", [True], ["**"], ["*.tmp"], ["/scratch/**"],
                         ["scratch/../scratch/**"], ["scr*/**"], ["scratch/**", "invalid"]):
            self.configure(patterns)
            self.abstain("rm scratch/a.tmp")
        for raw in ("bad toml", 'mode="normal"\nworkspaces=["."]', 'mode="normal"\ntemp_file_patterns=["scratch/**"]'):
            self.config.write_text(raw, encoding="utf-8", newline="\n")
            self.abstain("rm scratch/a.tmp")

    def test_policy_links_and_conflicts(self):
        for extra in ('[always_deny]\ncommand_prefixes=[["rm"]]', '[always_deny]\npaths=["scratch/**"]',
                      '[always_deny]\ncategories=["delete_non_temp"]',
                      '[dangerous_categories.owner.matchers]\ncommand_prefixes=[["rm"]]'):
            self.configure(extra=extra)
            self.abstain("rm scratch/a.tmp")
        self.configure()
        self.config.chmod(0o666)
        self.abstain("rm scratch/a.tmp")
        self.config.chmod(0o600)
        self.config.rename(self.base / "other")
        self.config.symlink_to(self.base / "other")
        self.abstain("rm scratch/a.tmp")

    def test_index_and_head_including_staged_removal(self):
        self.file("scratch/tracked.tmp")
        self.git("add", "scratch/tracked.tmp")
        self.allow("rm scratch/a.tmp")
        self.abstain("rm scratch/tracked.tmp", "rm scratch/a.tmp scratch/tracked.tmp")
        tree = self.git("write-tree")
        fixture = self.git("-c", "user.name=Fixture", "-c", "user.email=fixture",
                           "commit-tree", tree, "-m", "fixture")
        self.git("update-ref", "HEAD", fixture)
        self.git("update-index", "--force-remove", "scratch/tracked.tmp")
        self.abstain("rm scratch/tracked.tmp")
        self.allow("rm scratch/a.tmp")
        (self.repo / ".git/index").rename(self.base / "index")
        self.abstain("rm scratch/a.tmp")

    def test_nested_git_checkout_cannot_hide_outer_index(self):
        self.git("add", "scratch/a.tmp")
        self.git("init", "-q", "scratch")
        zone = self.repo / "scratch"
        self.assertEqual("", self.invoke(self.event("rm a.tmp", cwd=str(zone)), cwd=zone))

    def test_missing_or_corrupt_git_state(self):
        (self.repo / ".git/index").write_bytes(b"invalid")
        self.abstain("rm scratch/a.tmp")
        (self.repo / ".git").rename(self.repo / "other")
        self.abstain("rm scratch/a.tmp")

    def test_git_index_lock_or_redirect(self):
        self.file(".git/index.lock")
        self.abstain("rm scratch/a.tmp")
        (self.repo / ".git/index.lock").rename(self.base / "lock")
        self.git("add", "src/keep.txt")
        index = self.repo / ".git/index"
        index.rename(self.base / "other-index")
        index.symlink_to(self.base / "other-index")
        self.abstain("rm scratch/a.tmp")

    def test_owner_patterns_include_ignored_files_and_do_not_authorize_unmatched_siblings(self):
        self.file(".gitignore").write_text("scratch/\n", encoding="utf-8", newline="\n")
        self.allow("rm scratch/a.tmp")
        self.file("scratch2/a.tmp")
        self.abstain("rm scratch2/a.tmp")

    def test_repository_environment_cannot_override_index(self):
        self.git("add", "scratch/a.tmp")
        self.env.update(GIT_INDEX_FILE=str(self.base / "unused"), GIT_DIR=str(self.base / "unused"))
        self.abstain("rm scratch/a.tmp")

    def test_suffix_glob_requires_each_file_to_match(self):
        self.configure(["scratch/*.tmp"])
        self.file("scratch/keep.txt")
        self.file("scratch/sub/a.tmp")
        self.allow("rm scratch/a.tmp")
        self.abstain("rm scratch/a.tmp scratch/keep.txt", "rm scratch/sub/a.tmp", "rm -rf scratch/sub")

    def test_recursive_untracked_tree_and_mixed_batches(self):
        self.file("scratch/run/sub/a.tmp")
        self.file("scratch/run/b.tmp")
        for flag in ("-r", "-rf", "-fr"):
            self.allow(f"rm {flag} -- scratch/run")
        self.git("add", "scratch/run/sub/a.tmp")
        self.abstain("rm -rf scratch/run", "rm -rf scratch/a.tmp scratch/run")
        self.assertTrue((self.repo / "scratch/run/b.tmp").exists())

    def test_symlink_targets_parents_hardlinks_and_special_files(self):
        self.real_cli = True
        zone = self.repo / "scratch"
        (zone / "batch").mkdir()
        (zone / "batch/link").symlink_to(zone / "a.tmp")
        (zone / "outside").symlink_to(self.home)
        (self.home / "a.tmp").write_bytes(b"fixture")
        (zone / "alias").symlink_to(zone / "batch")
        self.file("scratch/batch/b.tmp")
        os.link(zone / "a.tmp", zone / "hard")
        os.mkfifo(zone / "pipe")
        self.abstain("rm scratch/batch/link", "rm -rf scratch/batch", "rm scratch/alias/b.tmp",
                     "rm scratch/outside/a.tmp", "rm scratch/hard", "rm scratch/a.tmp", "rm scratch/pipe")

    def test_control_files_and_nested_repositories(self):
        for leaf in ("AGENTS.md", "AGENTS.override.md", "agent-permission.toml", ".codex/config.toml", "default.rules",
                     "hooks.json", "config/settings.yaml", ".git/config", ".env.example"):
            self.file("scratch/set/" + leaf)
            self.abstain("rm scratch/set/" + leaf)
        self.abstain("rm -rf scratch/set")
        self.file("scratch/set/child.tmp")
        self.abstain("rm scratch/set/child.tmp")

    def test_limits_abstain_on_entire_tree(self):
        self.file("scratch/deep/" + "x/" * gate.MAX_DEPTH + "leaf")
        for n in range(gate.MAX_ENTRIES):
            self.file(f"scratch/large/{n}")
        self.abstain("rm -rf scratch/deep", "rm -rf scratch/large")

    def test_linux_mount_evidence_requires_one_numeric_id(self):
        target = self.repo / "scratch/a.tmp"
        if sys.platform == "linux" and Path("/proc/self/fdinfo").is_dir():
            self.assertEqual(gate.mount_id(target), gate.mount_id(self.repo))
        with (mock.patch.object(sys, "platform", "linux"),
              mock.patch.object(os, "O_PATH", os.O_RDONLY, create=True),
              mock.patch.object(Path, "read_text") as fdinfo):
            fdinfo.return_value = "pos:\t0\nmnt_id:\t42\nino:\t1\n"
            self.assertEqual(gate.mount_id(target), 42)
            for invalid in ("", "mnt_id: unknown", "mnt_id: 42\nmnt_id: 43"):
                fdinfo.return_value = invalid
                with self.assertRaises(ValueError):
                    gate.mount_id(target)

    def test_mixed_device_file_requires_same_mount_and_untracked_status(self):
        target = self.repo / "scratch/a.tmp"
        original = gate.stamp

        def overlay(path, **kwargs):
            info = original(path, **kwargs)
            return (info[0] + 1, *info[1:]) if path == target else info

        def check():
            gate.check(self.event().encode(), self.config, gate.time.monotonic() + 2)

        with (chdir(self.repo), mock.patch.dict(os.environ, self.env, clear=True),
              mock.patch.object(gate, "stamp", side_effect=overlay),
              mock.patch.object(gate, "mount_id", return_value=42) as mount):
            check()
            mount.side_effect = lambda p: 43 if p == target else 42
            with self.assertRaises(ValueError):
                check()
            mount.side_effect = OSError("mount unknown")
            with self.assertRaises(OSError):
                check()
            mount.side_effect = None
            self.git("add", "scratch/a.tmp")
            with self.assertRaises(ValueError):
                check()

    def test_replacement_during_git_lookup_abstains(self):
        path = self.repo / "scratch/a.tmp"

        def simulate_lookup(deadline, cmd, *args):
            if cmd == "rev-parse":
                return f"{self.repo}\n{self.repo}/.git\n".encode()
            path.rename(self.base / "original")
            path.write_bytes(b"replacement")
            return b""

        with mock.patch.object(gate, "git", side_effect=simulate_lookup), \
                mock.patch("os.getcwd", return_value=str(self.repo)), \
                self.assertRaises(ValueError):
            gate.check(self.event().encode(), self.config, gate.time.monotonic() + 2)
        self.assertEqual(path.read_bytes(), b"replacement")

    def test_timeout_or_unavailable_git_never_decides(self):
        for error in (subprocess.TimeoutExpired("git", 1), FileNotFoundError()):
            with mock.patch.object(gate.subprocess, "run", side_effect=error), \
                    mock.patch.object(sys, "argv", [SCRIPT, *self.args]), \
                    mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(self.event().encode()))), \
                    mock.patch.object(gate.signal, "signal"), mock.patch.object(gate.signal, "setitimer"), \
                    mock.patch("os.getcwd", return_value=str(self.repo)), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                gate.main()
                self.assertEqual(output.getvalue(), "")
                gate.subprocess.run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
