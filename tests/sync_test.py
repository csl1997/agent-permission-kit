#!/usr/bin/env python3
"""CLI tests for tools/sync.py (TDD: written before the implementation).

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). CLI cases use main() and subprocesses with
HOME, USERPROFILE, CODEX_HOME and CLAUDE_CONFIG_DIR inside a temporary directory,
and with Git isolated from any real configuration.

Contract: sync.py --config FILE [--target T[,T...]]... [--scope project|user]
          [--target-dir DIR] [--autonomy] [--apply] [--verbose]
  Targets: codex, claude_code, antigravity and hermes (automated).
  Targets come from --target (repeatable, comma-separated), else from the
  top-level TOML array sync_targets. The shared parser validates the shape of
  sync_targets even when --target is given; the CLI only overrides its names.
  Output: "=== {target} ===" per target, then
  "Summary: N succeeded, N failed, N manual guides".
  Each automated target runs its installer with the same --scope (default
  project), --target-dir, --autonomy, --apply and --verbose, and its stdout and
  stderr pass through unchanged. --target-dir needs exactly one distinct
  automated target. A failed installer does not stop later targets.
Most tests pass --scope user (run_sync's default); scope=None omits the flag.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("sync_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import json
import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

if __package__:
    from .cli_runner import isolated_env, run_cli
else:
    from cli_runner import isolated_env, run_cli

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "tools" / "sync.py"
TEMPLATE = ROOT / "templates" / "agent-permission.example.toml"
INSTALLERS = {
    "codex": ROOT / "tools" / "install_codex.py",
    "claude_code": ROOT / "tools" / "install_claude_code.py",
    "antigravity": ROOT / "tools" / "install_antigravity.py",
    "hermes": ROOT / "tools" / "install_hermes.py",
}
# File names the installers write.
OUTPUT_NAMES = {
    "codex": "agent_permission_kit.rules",
    "claude_code": "agent-permission-kit.settings.json",
    "antigravity": "agent-permission-kit.antigravity.settings.json",
    "hermes": "agent-permission-kit.hermes.policy.json",
}
FLAG_SETS = ((), ("--autonomy",), ("--verbose",), ("--autonomy", "--verbose"))

CHOICES = ("codex", "claude_code", "antigravity", "hermes")
MERGE = "Manual step: review and merge config.yaml"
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
        self.env = isolated_env({
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "CODEX_HOME": str(self.tmp / "codex_home"),
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude_home"),
            # Git, when an installer calls it (project scope), ignores real configuration and parent repositories.
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.tmp.parent),
        })
        self.config_path = self.tmp / "agent-permission.toml"

    def config(self, sync_targets=None):
        """Public example with a temporary workspace; sync_targets is a raw TOML line placed before the first table."""
        text = TEMPLATE.read_text(encoding="utf-8")
        workspace = '  "~/project",\n'
        self.assertEqual(1, text.count(workspace))
        # json.dumps escapes backslashes, so a Windows path stays a valid TOML basic string.
        text = text.replace(workspace, f'  {json.dumps(str(self.tmp / "workspace"), ensure_ascii=False)},\n')
        if sync_targets is not None:
            self.assertEqual(1, text.count("\n[network]\n"))
            text = text.replace("\n[network]\n", f"\n{sync_targets}\n\n[network]\n")
        tomllib.loads(text)
        self.config_path.write_text(text, encoding="utf-8", newline="\n")

    def run_tool(self, script, *args):
        """Any tool script with the same config, environment and working directory."""
        return run_cli(script, "--config", self.config_path, *args, cwd=self.tmp, env=self.env,
                       real=getattr(self, "real_cli", False), timeout=120)

    def run_sync(self, *args, scope="user"):
        """sync.py; scope=None leaves --scope out so the tool's own default applies."""
        return self.run_tool(SYNC, *(() if scope is None else ("--scope", scope)), *args)

    def run_installer(self, target, *args):
        return self.run_tool(INSTALLERS[target], *args)

    @staticmethod
    def decoded(data):
        """Decoded text with CRLF read as LF, for parsing only; byte comparisons use the raw bytes."""
        return data.decode().replace("\r\n", "\n")

    @staticmethod
    def peel(out, target, counts):
        """Installer bytes between exactly one heading and the final summary; all whitespace is kept."""
        eol = os.linesep
        heading = f"=== {target} ==={eol}".encode()
        summary = "Summary: {} succeeded, {} failed, {} manual guides{}".format(*counts, eol).encode()
        assert out.startswith(heading) and out.endswith(summary) and len(out) >= len(heading) + len(summary), out
        return out[len(heading):-len(summary)]

    @staticmethod
    def block_body(text, title):
        match = re.search(rf"^----- BEGIN {title} -----\n(.*?)^----- END {title} -----$", text, re.M | re.S)
        assert match, f"no {title} block"
        return match.group(1)

    def planned_payload(self, target, stdout):
        """The file bytes a preview or apply plans: the Codex rules text rebuilt from the new-file diff, or JSON."""
        text = self.decoded(stdout)
        if target == "hermes":
            payload = self.block_body(text, "POLICY JSON")
            self.assertEqual(json.loads(payload)["schema_version"], 1)
            return payload.encode()
        if target in ("claude_code", "antigravity"):
            payload = self.block_body(text, "JSON SNIPPET")
            self.assertIn("permissions", json.loads(payload))
            return payload.encode()
        lines = self.block_body(text, "DIFF").splitlines(keepends=True)
        self.assertTrue(lines[0].startswith("--- /dev/null"), lines[:1])
        self.assertTrue(all(line.startswith("+") for line in lines[1:] if not line.startswith("@@")), "not a new-file diff")
        return "".join(line[1:] for line in lines[3:]).encode()

    def assert_untouched(self, *dirs):
        self.assertEqual([], list(self.home.iterdir()))
        for path in (self.tmp / "codex_home", self.tmp / "claude_home", *dirs):
            self.assertFalse(path.exists(), path)

    def assert_ok(self, proc, headings, counts):
        out = self.decoded(proc.stdout)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual(headings, re.findall(r"^=== (.+) ===$", out, re.M))
        self.assertEqual("Summary: {} succeeded, {} failed, {} manual guides".format(*counts), out.splitlines()[-1])

    def assert_rejected(self, proc, *mentions):
        """Non-zero exit with a diagnostic and nothing dispatched or written."""
        err = self.decoded(proc.stderr)
        self.assertNotEqual(0, proc.returncode)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("===", self.decoded(proc.stdout))
        self.assertNotIn("Summary:", self.decoded(proc.stdout))
        for text in mentions:
            self.assertIn(text, err)
        self.assertEqual([], list(self.home.iterdir()))
        self.assertFalse((self.tmp / "codex_home").exists() or (self.tmp / "claude_home").exists())

    def test_toml_targets_run_in_listed_order(self):
        self.config('sync_targets = ["claude_code", "hermes", "antigravity", "codex"]')
        self.assert_ok(self.run_sync(), ["claude_code", "hermes", "antigravity", "codex"], (4, 0, 0))

    def test_starter_generates_six_command_checks_with_and_without_autonomy(self):
        starter = (ROOT / "templates" / "agent-permission.starter.toml").read_bytes()
        self.config_path.write_bytes(starter)
        commands = ("rm", "rmdir", "unlink", "git clean", "git rm", "git push")
        for target in INSTALLERS:
            for flags in ((), ("--autonomy",)):
                with self.subTest(target=target, flags=flags):
                    proc = self.run_tool(ROOT / "tools" / f"generate_{target}.py", *flags)
                    self.assertEqual(0, proc.returncode, proc.stderr)
                    out = self.decoded(proc.stdout)
                    if target == "codex":
                        data = tomllib.loads(self.block_body(out, "TOML SNIPPET"))
                        profile = data["permissions"]["agent_permission_kit"]
                        self.assertEqual({"enabled": True}, profile["network"])
                        self.assertNotIn("network_proxy", data.get("features", {}))
                        self.assertIn(str(self.tmp), profile["workspace_roots"])
                        rules = self.block_body(out, "RULES").splitlines()
                        self.assertCountEqual(
                            [f'prefix_rule(pattern = {json.dumps(cmd.split())}, decision = "prompt")'
                             for cmd in commands],
                            [line for line in rules if line.startswith("prefix_rule(")],
                        )
                    elif target == "hermes":
                        snapshot = json.loads(self.block_body(out, "POLICY JSON"))
                        self.assertCountEqual(snapshot["ask"]["command_prefixes"], [cmd.split() for cmd in commands])
                        self.assertFalse(snapshot["allow"]["command_prefixes"])
                        self.assertEqual(bool(snapshot["protected_paths"]), bool(flags))
                    else:
                        perms = json.loads(self.block_body(out, "JSON SNIPPET"))["permissions"]
                        fmt = "Bash({} *)" if target == "claude_code" else "command({})"
                        self.assertCountEqual([fmt.format(cmd) for cmd in commands], perms["ask"])
                        self.assertFalse(perms["allow"])
                    self.assertEqual(starter, self.config_path.read_bytes())
                    self.assert_untouched()

    def test_network_modes_across_installers(self):
        base = 'mode = "normal"\nworkspaces = ["."]\nsync_targets = ["codex","claude_code","antigravity"]\n'
        for mode in (None, "unrestricted", "allowlist", "offline"):
            with self.subTest(mode=mode):
                text = base + (f'[network]\nmode = "{mode}"\n' if mode else "")
                if mode == "allowlist":
                    text += 'allowed_domains = ["api.example.org"]\n'
                self.config_path.write_text(text, encoding="utf-8", newline="\n")
                proc = self.run_sync("--autonomy")
                self.assert_ok(proc, ["codex", "claude_code", "antigravity"], (3, 0, 0))
                self.assertEqual(3, proc.stdout.count(b"network: " + (mode or "unrestricted").encode()))
                self.assertEqual(mode == "allowlist", b"network_proxy = true" in proc.stdout)
                self.assertEqual(mode == "allowlist", b'"allowedDomains"' in proc.stdout)
                self.assertEqual(mode == "allowlist", b"read_url(api.example.org)" in proc.stdout)
                self.assertIn(b"enabled = false" if mode == "offline" else b"enabled = true", proc.stdout)
                self.assert_untouched()

    def test_invalid_policy_fails_all_installers_before_writing(self):
        base = 'mode = "normal"\nworkspaces = ["."]\n'
        cases = {
            "category typo": (base + '[dangerous_category.git_push]\n', "dangerous_categories"),
            "deny typo": (base + '[always_denyy]\ncommand_prefixes = [["fakecli"]]\n', "always_deny"),
            "unknown": (base + 'private_marker = "private_value"\n', "top-level"),
            "empty roots": ('mode = "normal"\nworkspaces = []\n', "workspaces"),
            "implicit offline": (base + '[network]\nallowed_domains = []\n', "network.mode"),
            "empty allowlist": (base + '[network]\nmode = "allowlist"\n', "offline or unrestricted"),
            "offline allow": (base + '[network]\nmode = "offline"\n[always_allow]\ndomains = ["example.org"]\n',
                              "always_allow.domains"),
            "unrestricted allow": (base + '[network]\nmode = "unrestricted"\nallowed_domains = ["example.org"]\n',
                                   "allowlist"),
            "network typo": (base + '[network]\nallowed_domain = []\n', "network"),
        }
        for value in ("-1", "0", "1.5", "true", '"120"'):
            cases[f"timeout {value}"] = (base + f"approval_timeout_seconds = {value}\n", "approval_timeout_seconds")
        for label, (config, field) in cases.items():
            with self.subTest(label):
                self.config_path.write_text(config, encoding="utf-8", newline="\n")
                proc = self.run_sync("--target", "codex,claude_code,antigravity", "--apply")
                self.assertNotEqual(0, proc.returncode)
                self.assertIn(b"0 succeeded, 3 failed", proc.stdout)
                self.assertIn(field, self.decoded(proc.stderr))
                self.assertNotIn(b"private_marker", proc.stderr)
                self.assertNotIn(b"private_value", proc.stderr)
                self.assertNotIn(b"Traceback", proc.stderr)
                self.assert_untouched()

    def test_omitted_builtins_stay_omitted_and_custom_categories_work(self):
        base = ('mode = "normal"\nworkspaces = ["."]\napproval_timeout_seconds = 1\n'
                'sync_targets = ["codex", "claude_code", "antigravity"]\npresets = []\ncodex_allow_outside_sandbox = []\n')
        custom = '[dangerous_categories.deploy]\nmatchers = { command_prefixes = [["fakecli"]] }\n'
        for categories in ("", custom, custom + "[dangerous_categories.git_push]\n"):
            with self.subTest(categories=categories):
                self.config_path.write_text(base + categories, encoding="utf-8", newline="\n")
                proc = self.run_sync("--autonomy")
                self.assert_ok(proc, ["codex", "claude_code", "antigravity"], (3, 0, 0))
                for marker in (b'pattern = ["git", "push"]', b'Bash(git push *)', b'command(git push)'):
                    self.assertEqual("git_push" in categories, marker in proc.stdout)
                for marker in (b'pattern = ["fakecli"]', b'Bash(fakecli *)', b'command(fakecli)'):
                    self.assertEqual(bool(categories), marker in proc.stdout)
                self.assert_untouched()

    def test_hermes_preview_includes_manual_activation_and_writes_nothing(self):
        self.config('sync_targets = ["hermes"]')
        proc = self.run_sync()
        self.assert_ok(proc, ["hermes"], (1, 0, 0))
        out = self.decoded(proc.stdout)
        self.assertIn(MERGE, out)
        self.assertIn("docs/adapters_hermes.md", out)
        self.assertIn("POLICY JSON", out)
        self.assertEqual([], list(self.home.iterdir()))

    def test_in_process_dispatch_matches_real_cli_and_restores_state(self):
        before = (dict(os.environ), Path.cwd(), sys.argv, sys.path.copy(), tempfile.tempdir,
                  sys.stdin, sys.stdout, sys.stderr, sys.dont_write_bytecode)
        self.config()
        for targets in ("codex,claude_code,antigravity,hermes", "unknown"):
            args = ("--config", self.config_path, "--scope", "user", "--target", targets, "--autonomy")
            child = run_cli(SYNC, *args, cwd=self.tmp, env=self.env, real=True)
            inline = run_cli(SYNC, *args, cwd=self.tmp, env=self.env)
            self.assertEqual((child.returncode, child.stdout, child.stderr),
                             (inline.returncode, inline.stdout, inline.stderr))
            self.assertTrue(before == (dict(os.environ), Path.cwd(), sys.argv, sys.path, tempfile.tempdir,
                                      sys.stdin, sys.stdout, sys.stderr, sys.dont_write_bytecode))

    def test_utf8_text_matches_real_cli_under_legacy_output_encoding(self):
        env = dict(self.env, PYTHONIOENCODING="cp1252")
        script = ROOT / "tools" / "doctor.py"
        for text in (False, True):
            results = [run_cli(script, "--lang", "zh", cwd=self.tmp, env=env, real=real, text=text)
                       for real in (True, False)]
            for result in results:
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("静态样例" if text else "静态样例".encode("utf-8"), result.stdout)
            self.assertEqual(results[0].stdout, results[1].stdout)
            self.assertEqual(results[0].stderr, results[1].stderr)

    def test_cli_repeats_and_commas_dedupe_in_first_seen_order(self):
        self.real_cli = True
        self.config()
        proc = self.run_sync("--target", "codex,claude_code,codex", "--target", "claude_code", "--target", "hermes,codex")
        self.assert_ok(proc, ["codex", "claude_code", "hermes"], (3, 0, 0))

    def test_cli_overrides_unknown_but_well_formed_toml_names(self):
        self.config('sync_targets = ["bogus"]')
        self.assert_ok(self.run_sync("--target", "codex"), ["codex"], (1, 0, 0))

    def test_malformed_sync_targets_are_rejected_before_dispatch_without_cli(self):
        for label, line in BAD_SHAPES.items():
            self.config(line)
            with self.subTest(label):
                self.assert_rejected(self.run_sync(), "sync_targets")

    def test_malformed_sync_targets_still_fail_the_installer_with_cli(self):
        """With --target, sync does not open the config itself; each installer still validates it."""
        for label, line in BAD_SHAPES.items():
            self.config(line)
            with self.subTest(label):
                proc = self.run_sync("--target", "codex")
                self.assertNotEqual(0, proc.returncode)
                self.assertIn("sync_targets", self.decoded(proc.stderr))
                self.assertIn("1 failed", self.decoded(proc.stdout))

    def test_target_selection_applies_the_strict_source_checks(self):
        """Reading sync_targets uses the strictest installer source rules; --target does not read at all."""
        for folder, expected in (
            (".claude", "outside any .claude"),
            (".gemini", "outside any .gemini"),
            ("antigravity-cli", "outside any .gemini"),
            ("mcp_config.json", "outside any .gemini"),
        ):
            with self.subTest(folder=folder):
                hidden = self.tmp / folder
                hidden.mkdir()
                cfg = hidden / "agent-permission.toml"
                cfg.write_text('sync_targets = ["hermes"]\n', encoding="utf-8", newline="\n")
                proc = self.run_tool(SYNC, "--scope", "user", "--config", str(cfg))
                self.assertNotEqual(0, proc.returncode)
                self.assertIn(expected, self.decoded(proc.stderr))
                self.assertNotIn("===", self.decoded(proc.stdout))
                proc = self.run_tool(SYNC, "--scope", "user", "--config", str(cfg), "--target", "hermes")
                self.assertNotEqual(0, proc.returncode)
                self.assertIn("=== hermes ===", self.decoded(proc.stdout))
                self.assertIn("Summary: 0 succeeded, 1 failed, 0 manual guides", self.decoded(proc.stdout))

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

    def test_cli_replaces_valid_toml_targets(self):
        """A real, valid sync_targets list is replaced by --target, not merged with it."""
        cases = (('sync_targets = ["claude_code"]', "codex", ["codex"], (1, 0, 0)),
                 ('sync_targets = ["codex", "claude_code"]', "hermes", ["hermes"], (1, 0, 0)),
                 ('sync_targets = ["hermes"]', "antigravity,codex", ["antigravity", "codex"], (2, 0, 0)))
        for line, cli, headings, counts in cases:
            self.config(line)
            with self.subTest(line=line, cli=cli):
                self.assert_ok(self.run_sync("--target", cli), headings, counts)

    def test_single_target_output_is_installer_preview_byte_for_byte(self):
        self.config()
        for target in INSTALLERS:
            for flags in FLAG_SETS:
                with self.subTest(target=target, flags=flags):
                    direct = self.run_installer(target, "--scope", "user", *flags)
                    self.assertEqual(0, direct.returncode, direct.stderr)
                    self.assertIn(b"PREVIEW (no files were written", direct.stdout)
                    if target == "codex" and "--autonomy" in flags:
                        self.assertIn(b"config target:", direct.stdout)  # the flag really changes the plan
                    proc = self.run_sync("--target", target, *flags)
                    self.assertEqual(0, proc.returncode, proc.stderr)
                    self.assertEqual(direct.stdout, self.peel(proc.stdout, target, (1, 0, 0)))
                    self.assertEqual(direct.stderr, proc.stderr)
                    self.assert_untouched()

    def test_apply_with_target_dir_writes_the_previewed_payload(self):
        self.config()
        cases = (("codex", "codex", (1, 0, 0)), ("claude_code", "claude_code", (1, 0, 0)),
                 ("antigravity", "antigravity", (1, 0, 0)),
                 ("hermes", "hermes", (1, 0, 0)))
        for n, (names, auto, counts) in enumerate(cases):
            out = self.tmp / f"out-{n}"
            target_file = out / OUTPUT_NAMES[auto]
            args = ("--target", names, "--target-dir", str(out))
            with self.subTest(names=names):
                preview = self.run_sync(*args)
                self.assert_ok(preview, names.split(","), counts)
                self.assertIn(b"PREVIEW (no files were written", preview.stdout)
                self.assertFalse(out.exists())
                payload = self.planned_payload(auto, preview.stdout)
                self.assertTrue(payload)

                applied = self.run_sync(*args, "--apply")
                self.assert_ok(applied, names.split(","), counts)
                self.assertIn(b"mode: APPLY", applied.stdout)
                self.assertIn(b"result: installed", applied.stdout)
                self.assertEqual(payload, target_file.read_bytes())
                self.assertEqual(payload, self.planned_payload(auto, applied.stdout))
                self.assertEqual([OUTPUT_NAMES[auto]], sorted(p.name for p in out.iterdir()))
                self.assert_untouched()
                if "hermes" in names:
                    self.assertIn(MERGE.encode(), applied.stdout)

    def test_target_dir_needs_exactly_one_automated_target(self):
        self.config()
        out = self.tmp / "out"
        rejected = {"two automated": ("--target", "codex,claude_code"),
                    "two automated (antigravity)": ("--target", "codex,antigravity"),
                    "three automated": ("--target", "codex,claude_code,hermes"),
                    "two including Hermes": ("--target", "hermes,codex"),
                    "Hermes and agy": ("--target", "hermes,antigravity")}
        for label, targets in rejected.items():
            for extra in ((), ("--apply",)):
                with self.subTest(label, extra=extra):
                    self.assert_rejected(self.run_sync(*targets, "--target-dir", str(out), *extra), "--target-dir")
                    self.assertFalse(out.exists())
        for label, line in {"two in sync_targets": 'sync_targets = ["claude_code", "codex"]',
                            "with Hermes": 'sync_targets = ["hermes","antigravity"]'}.items():
            self.config(line)
            with self.subTest(label):
                self.assert_rejected(self.run_sync("--target-dir", str(out), "--apply"), "--target-dir")
                self.assertFalse(out.exists())
        self.config()
        for names, headings, counts in (("hermes,hermes", ["hermes"], (1, 0, 0)),
                                        ("antigravity,antigravity", ["antigravity"], (1, 0, 0)),
                                        ("claude_code,claude_code", ["claude_code"], (1, 0, 0))):
            with self.subTest(names=names):
                self.assert_ok(self.run_sync("--target", names, "--target-dir", str(out)), headings, counts)
                self.assertFalse(out.exists())
        with self.subTest("repeated --target"):
            self.assert_ok(self.run_sync("--target", "codex", "--target", "codex", "--target-dir", str(out)), ["codex"], (1, 0, 0))
            self.assertFalse(out.exists())

    def test_empty_target_dir_is_rejected_before_dispatch(self):
        """--target-dir= is not 'absent': it must fail with a --target-dir diagnostic and write nothing under HOME."""
        self.config()
        proc = self.run_sync("--target", "codex", "--target-dir=", "--apply")
        self.assert_rejected(proc, "--target-dir")
        self.assert_untouched()

    def check_first_installer_failure(self, apply):
        """Codex fails first (a regular file sits where its rules directory must be); the rest still run."""
        self.config()
        blocker = self.home / ".codex" / "rules"
        blocker.parent.mkdir()
        blocker.write_bytes(b"not a directory\n")
        proc = self.run_sync("--target", "codex,claude_code,hermes", *(("--apply",) if apply else ()))
        out, err = self.decoded(proc.stdout), self.decoded(proc.stderr)
        self.assertNotEqual(0, proc.returncode)
        self.assertNotIn("Traceback", err)
        self.assertIn("not a directory", err)
        self.assertEqual(["codex", "claude_code", "hermes"], re.findall(r"^=== (.+) ===$", out, re.M))
        self.assertEqual("Summary: 2 succeeded, 1 failed, 0 manual guides", out.splitlines()[-1])
        self.assertEqual(1, out.count("Summary:"))
        claude = re.search(r"^=== claude_code ===\n(.*?)(?=^=== )", out, re.M | re.S).group(1)
        self.assertIn("mode: APPLY" if apply else "PREVIEW (no files were written", claude)
        self.assertIn(MERGE, out)
        self.assertEqual(b"not a directory\n", blocker.read_bytes())
        self.assertEqual(["rules"], [p.name for p in (self.home / ".codex").iterdir()])
        settings = self.home / ".claude" / OUTPUT_NAMES["claude_code"]
        installed = self.home / ".hermes/agent-hooks" / OUTPUT_NAMES["hermes"]
        self.assertEqual(installed.exists(), apply)
        if apply:
            self.assertEqual(self.planned_payload("hermes", proc.stdout), installed.read_bytes())
            self.assertEqual(self.planned_payload("claude_code", proc.stdout), settings.read_bytes())
        else:
            self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.tmp / "codex_home").exists() or (self.tmp / "claude_home").exists())

    def test_first_installer_failure_continues_in_preview(self):
        self.real_cli = True
        self.check_first_installer_failure(apply=False)

    def test_first_installer_failure_continues_and_later_files_need_apply(self):
        self.check_first_installer_failure(apply=True)

    def test_external_config_note_keeps_project_install_in_current_repo(self):
        other = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="apk-other-"))).resolve()
        for repo in (self.tmp, other):
            subprocess.run(["git", "init", "-q", "--template="], check=True, cwd=repo, env=self.env,
                           capture_output=True)
        self.config_path.write_text('mode = "normal"\nworkspaces = ["."]\n', encoding="utf-8", newline="\n")
        target = "claude_code"
        args = ("--target", target)
        local = self.run_sync(*args, scope="project")
        self.assert_ok(local, [target], (1, 0, 0))
        self.assertNotIn(b"note:", local.stderr)
        external = other / self.config_path.name
        external.write_bytes(self.config_path.read_bytes())
        self.config_path = external
        direct = self.run_installer(target, "--scope", "project")
        self.assertEqual(0, direct.returncode, direct.stderr)
        applied = self.run_sync(*args, "--apply", scope="project")
        self.assert_ok(applied, [target], (1, 0, 0))
        notes = [line for line in self.decoded(applied.stderr).splitlines() if line.startswith("note:")]
        self.assertEqual(len(notes), 1)
        for part in ("current Git repository", "--config", 'workspaces = ["."]', "TOML"):
            self.assertIn(part, notes[0])
        installed = self.tmp / ".claude" / OUTPUT_NAMES[target]
        self.assertEqual(self.planned_payload(target, direct.stdout), installed.read_bytes())
        self.assertFalse((other / ".claude").exists())
        for preview in (self.run_sync(*args), self.run_sync(*args, "--target-dir", str(self.tmp / "out"),
                                                          scope="project")):
            self.assert_ok(preview, [target], (1, 0, 0))
            self.assertNotIn(b"note:", preview.stderr)

    def test_default_scope_is_project_not_user(self):
        """Without --scope the installers need a Git work tree; the temporary directory has none (or git is missing)."""
        self.config()
        proc = self.run_sync("--target", "codex,claude_code", scope=None)
        out = self.decoded(proc.stdout)
        self.assertNotEqual(0, proc.returncode)
        err = self.decoded(proc.stderr)
        self.assertNotIn("note:", err)
        # tools/_common.git_toplevel reports a missing git binary differently from a non-repository.
        self.assertTrue("not inside a Git work tree" in err or "project scope: git is unavailable" in err, err)
        self.assertEqual(["codex", "claude_code"], re.findall(r"^=== (.+) ===$", out, re.M))
        self.assertEqual("Summary: 0 succeeded, 2 failed, 0 manual guides", out.splitlines()[-1])
        self.assert_untouched()

    def test_help_tells_to_apply_only_after_human_approval(self):
        proc = subprocess.run([sys.executable, "-B", str(SYNC), "--help"], cwd=self.tmp, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        self.assertEqual(0, proc.returncode, proc.stderr)
        text = " ".join(proc.stdout.decode().split()).lower()
        self.assertRegex(text, r"only run --apply after (?:the )?human approval of (?:the )?exact changes")
        for flag in ("--scope", "--target-dir", "--autonomy", "--apply", "--verbose"):
            self.assertIn(flag, text)


if __name__ == "__main__":
    unittest.main()
