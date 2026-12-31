#!/usr/bin/env python3
"""Isolated CLI tests for tools/generate_antigravity.py and tools/install_antigravity.py.

Usage: python3 -m unittest tests/generate_antigravity_test.py
Standard library only (Python 3.11 or newer). Runs inside isolated temporary directories
with fake HOME and never reads or modifies real user settings. When agy CLI is installed,
also runs offline `agy --server --settings` positive and negative schema checks.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_antigravity_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import json
import os
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if __package__:
    from .cli_runner import cli_text, isolated_env, run_cli, symlink
else:
    from cli_runner import cli_text, isolated_env, run_cli, symlink

ROOT = Path(__file__).resolve().parent.parent
GENERATE = ROOT / "tools" / "generate_antigravity.py"
INSTALL = ROOT / "tools" / "install_antigravity.py"
sys.path.insert(0, str(ROOT / "tools"))
import generate_antigravity as G  # noqa: E402

SCHEMA_URL = G.SCHEMA_URL
SETTINGS_NAME = G.SETTINGS_NAME
PRE_311 = (3, 10, 14, "final", 0)


def section(text, title):
    match = re.search(rf"^----- BEGIN {title} -----\n(.*?)^----- END {title} -----$", text, re.M | re.S)
    return match.group(1) if match else None


def find_agy():
    found = shutil.which("agy")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "agy"
    return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def toml_val(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_val(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} = {toml_val(v)}" for k, v in value.items()) + "}"
    return str(value)


def make_config(mode="normal", workspaces=("~/project",), domains=(), allow=None, deny=None, cats=None,
                autonomy=None, ack=None, presets=None, extra_top="", tail="", network_mode=None):
    lines = [f'mode = "{mode}"', f"workspaces = {toml_val(list(workspaces))}", "temp_file_patterns = []",
             "approval_timeout_seconds = 120"]
    if "[[learned_rules]]" not in tail:
        lines.append("learned_rules = []")
    if ack is not None:
        lines.append(f"acknowledge_code_exec = {toml_val(ack)}")
    if presets is not None:
        lines.append(f"presets = {toml_val(list(presets))}")
    if extra_top:
        lines.append(extra_top.strip())
    network_mode = network_mode or ("allowlist" if domains or (allow or {}).get("domains") else "unrestricted")
    lines += ["", "[network]", f'mode = "{network_mode}"', f"allowed_domains = {toml_val(list(domains))}"]
    for name, table in (("always_allow", allow or {}), ("always_deny", deny or {})):
        lines.append(f"\n[{name}]")
        for key in ("command_prefixes", "paths", "domains", "tools", "categories"):
            lines.append(f"{key} = {toml_val(list(table.get(key, ())))}")
    if cats is None:
        cats = {
            "delete_non_temp": {},
            "git_push": {},
            "external_message": {},
            "payment": {},
        }
    for cid, matchers in cats.items():
        lines += [f"\n[dangerous_categories.{cid}]", 'description = "Test category."',
                  f"matchers = {toml_val(matchers)}"]
    if autonomy is not None:
        lines.append("\n[autonomy]")
        for k, v in autonomy.items():
            lines.append(f"{k} = {toml_val(v)}")
    if tail:
        lines += ["", tail.strip()]
    return "\n".join(lines) + "\n"


class AntigravityAdapterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="apk-agy-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.aux = self.tmp / "inputs"
        self.target = self.tmp / "out"
        for d in (self.home, self.work, self.aux):
            d.mkdir(mode=0o700)
        self.env = isolated_env({
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.tmp.parent),
        })

    def cfg(self, text=None, **kw):
        path = self.aux / "agent-permission.toml"
        path.write_text(make_config(**kw) if text is None else text, encoding="utf-8", newline="\n")
        return path

    def run_tool(self, script, *args, cwd=None):
        proc = run_cli(script, *args, cwd=cwd or self.work, env=self.env,
                       real=getattr(self, "real_cli", False))
        return SimpleNamespace(rc=proc.returncode, out=cli_text(proc.stdout), err=cli_text(proc.stderr))

    def parsed(self, result):
        body = section(result.out, "JSON SNIPPET")
        self.assertIsNotNone(body, result.out)
        return json.loads(body)

    # --- version guard & rule validation -------------------------------------

    def test_requires_python_311(self):
        for path, msg in (
            (GENERATE, "generate_antigravity.py requires Python 3.11 or newer (tomllib)"),
            (INSTALL, "install_antigravity.py requires Python 3.11 or newer (tomllib)"),
        ):
            with self.subTest(script=path.name):
                with mock.patch.object(sys, "version_info", PRE_311):
                    with self.assertRaises(SystemExit) as raised:
                        runpy.run_path(str(path), run_name="_agy_ver_guard_" + path.stem)
                self.assertEqual(msg, raised.exception.code)

    def test_strict_rule_validator_rejects_malformed_and_unsandboxed(self):
        for good in ("command(git status)", "read_file(/var/log)", "write_file(~/project/a)",
                     "read_url(example.com)", "execute_url(example.com)", "mcp(mail/send_email)", "mcp(pay/*)"):
            self.assertTrue(G.valid_rule(good), good)
        for bad in ("unsandboxed(git push)", "bad_action(foo)", "command()", "command (git)",
                    "command(regex:git.*)", "command(a(b))", "read_file( /tmp )", "command(git\nstatus)"):
            self.assertFalse(G.valid_rule(bad), bad)

    # --- core selector translation -------------------------------------------

    def test_network_modes_leave_terminal_sandbox_enabled(self):
        for mode in ("unrestricted", "offline", "allowlist"):
            hosts = ["api.example.org"] if mode == "allowlist" else []
            path = self.cfg(network_mode=mode, domains=hosts, deny={"domains": ["blocked.example.org"]})
            result = self.run_tool(GENERATE, "--config", path, "--autonomy")
            data = self.parsed(result)
            self.assertEqual({"permissions", "enableTerminalSandbox", "agentMode", "toolPermission"}, set(data))
            self.assertTrue(data["enableTerminalSandbox"])
            self.assertEqual([f"read_url({h})" for h in hosts], data["permissions"]["allow"])
            for action in ("read_url", "execute_url"):
                self.assertIn(f"{action}(blocked.example.org)", data["permissions"]["deny"])
            self.assertIn(f"network: {mode}: terminal sandbox", result.out)
            self.assertIn("no global egress guarantee", result.out)

    def test_normal_mode_commands_domains_mcp_and_paths(self):
        self.real_cli = True
        cfg_path = self.cfg(
            workspaces=["~/project"],
            domains=["registry.example.org", "blocked.example.org"],
            allow={
                "command_prefixes": [["git", "status"], ["regex:bad"], ["sh", "-c", "echo hi"]],
                "domains": ["docs.example.org"],
                "tools": ["mcp__docs__read_page", "github/get_issue", "mcp__*"],
                "paths": ["build/output/", "glob/**"],
                "categories": ["custom_cat"],
            },
            deny={
                "command_prefixes": [["git", "reset", "--hard"], ["sudo"]],
                "domains": ["blocked.example.org"],
                "tools": ["mcp__payments__*", "mail/send_bulk", "mcp__bare", "Bash"],
                "paths": ["secrets/.env", "deploy/**", "../escape", "!keep.txt"],
            },
            cats={
                "delete_non_temp": {},
                "git_push": {},
                "external_message": {"tools": ["mcp__mail__send_email", "slack/post_message"]},
                "payment": {"tools": ["mcp__stripe__*"], "domains": ["pay.example.org"]},
            },
        )
        res = self.run_tool(GENERATE, "--config", cfg_path)
        self.assertEqual(0, res.rc, res.err)
        doc = self.parsed(res)
        self.assertNotIn("$schema", doc)
        self.assertEqual({"permissions"}, set(doc))
        self.assertNotIn("hooks", doc)
        perms = doc["permissions"]
        all_rules = perms["allow"] + perms["ask"] + perms["deny"]
        self.assertTrue(all(G.valid_rule(r) for r in all_rules), all_rules)
        self.assertFalse(any(r.startswith("unsandboxed(") for r in all_rules))

        self.assertIn("command(git status)", perms["allow"])
        self.assertIn("read_url(registry.example.org)", perms["allow"])
        self.assertIn("read_url(docs.example.org)", perms["allow"])
        self.assertIn("mcp(docs/read_page)", perms["allow"])
        self.assertIn("mcp(github/get_issue)", perms["allow"])
        self.assertIn("read_file(~/project/build/output)", perms["allow"])
        self.assertIn("write_file(~/project/build/output)", perms["allow"])
        # mcp__* is never allowed in allow; blocked.example.org resolves to deny (not allow)
        self.assertNotIn("mcp(*)", perms["allow"])
        self.assertNotIn("read_url(blocked.example.org)", perms["allow"])
        self.assertFalse(any("execute_url(" in r for r in perms["allow"]))

        self.assertIn("command(git push)", perms["ask"])
        self.assertIn("command(rm)", perms["ask"])
        self.assertIn("mcp(mail/send_email)", perms["ask"])
        self.assertIn("mcp(slack/post_message)", perms["ask"])
        self.assertIn("mcp(stripe/*)", perms["ask"])
        self.assertIn("read_url(pay.example.org)", perms["ask"])
        self.assertIn("execute_url(pay.example.org)", perms["ask"])

        self.assertIn("command(git reset --hard)", perms["deny"])
        self.assertIn("command(sudo)", perms["deny"])
        self.assertIn("read_url(blocked.example.org)", perms["deny"])
        self.assertIn("execute_url(blocked.example.org)", perms["deny"])
        self.assertIn("mcp(payments/*)", perms["deny"])
        self.assertIn("mcp(mail/send_bulk)", perms["deny"])
        self.assertIn("read_file(~/project/secrets/.env)", perms["deny"])
        self.assertIn("write_file(~/project/secrets/.env)", perms["deny"])

        report = section(res.out, "COVERAGE REPORT")
        self.assertIn("not translated: always_deny.paths[1]: glob pattern is not supported by Antigravity path rules (use a plain directory path without /** to match recursively)", report)
        self.assertIn("not translated: always_allow.paths[1]: glob pattern is not supported by Antigravity path rules (use a plain directory path without /** to match recursively)", report)
        self.assertIn("not translated: always_allow.tools[2]: mcp__* is supported in deny/ask only, not allow", report)
        self.assertIn("not translated: always_allow.command_prefixes[1]:", report)
        self.assertIn("not translated: always_deny.tools[2]: bare server-level MCP name", report)
        self.assertIn("not translated: always_allow.categories[0]:", report)
        self.assertIn("conflict: identical entry requested as allow", report)
        self.assertNotIn("advisory:", report)

    def test_precedence_owner_allow_covers_builtin_and_deny_wins(self):
        cfg_path = self.cfg(
            allow={"command_prefixes": [["git"], ["rm", "-i"]]},
            deny={"command_prefixes": [["git", "push"]]},
        )
        res = self.run_tool(GENERATE, "--config", cfg_path)
        self.assertEqual(0, res.rc, res.err)
        perms = self.parsed(res)["permissions"]
        self.assertIn("command(git)", perms["allow"])
        self.assertIn("command(git push)", perms["deny"])
        self.assertNotIn("command(git clean)", perms["ask"])
        self.assertNotIn("command(git rm)", perms["ask"])
        self.assertIn("command(rm)", perms["ask"])
        report = section(res.out, "COVERAGE REPORT")
        self.assertIn("conflict: overlap: always_allow.command_prefixes[1]", report)

    def test_code_exec_warning_and_acknowledge(self):
        plain = self.run_tool(GENERATE, "--config", self.cfg(allow={"command_prefixes": [["python3"]]}))
        acked = self.run_tool(GENERATE, "--config", self.cfg(allow={"command_prefixes": [["python3"]]}, ack=True))
        self.assertEqual(0, plain.rc)
        self.assertEqual(0, acked.rc)
        self.assertIn("WARNING: high risk: arbitrary code execution:", section(plain.out, "COVERAGE REPORT"))
        self.assertNotIn("arbitrary code execution", section(acked.out, "COVERAGE REPORT"))
        self.assertEqual(self.parsed(plain), self.parsed(acked))

    # --- autonomy mode & hard rule 2 -----------------------------------------

    def test_autonomy_strict_normal_and_full_variants(self):
        # strict --autonomy adds no autonomy keys
        r_strict = self.run_tool(GENERATE, "--config", self.cfg(mode="strict"), "--autonomy")
        self.assertEqual(0, r_strict.rc, r_strict.err)
        self.assertEqual({"permissions"}, set(self.parsed(r_strict)))

        # normal --autonomy (default control-plane + instruction files protected)
        cfg_norm = self.cfg(mode="normal", workspaces=["."], domains=["api.example.org"])
        r_norm = self.run_tool(GENERATE, "--config", cfg_norm, "--autonomy")
        self.assertEqual(0, r_norm.rc, r_norm.err)
        d_norm = self.parsed(r_norm)
        self.assertEqual("accept-edits", d_norm["agentMode"])
        self.assertEqual("proceed-in-sandbox", d_norm["toolPermission"])
        self.assertIs(True, d_norm["enableTerminalSandbox"])
        self.assertNotIn("hooks", d_norm)
        denies = d_norm["permissions"]["deny"]
        self.assertIn(f"write_file({self.aux.as_posix()}/agent-permission.toml)", denies)
        self.assertIn(f"write_file({self.aux.as_posix()}/.agents/rules/agent-permission.md)", denies)
        self.assertIn(f"write_file({self.aux.as_posix()}/AGENTS.md)", denies)
        self.assertIn(f"write_file({self.aux.as_posix()}/GEMINI.md)", denies)
        self.assertIn(f"write_file({self.home.as_posix()}/.gemini/antigravity-cli/settings.json)", denies)

        # normal --autonomy with protect_instruction_files = false
        cfg_noinst = self.cfg(mode="normal", workspaces=["."], autonomy={"protect_instruction_files": False})
        r_noinst = self.run_tool(GENERATE, "--config", cfg_noinst, "--autonomy")
        self.assertEqual(0, r_noinst.rc, r_noinst.err)
        denies_ni = self.parsed(r_noinst)["permissions"]["deny"]
        self.assertNotIn(f"write_file({self.aux.as_posix()}/AGENTS.md)", denies_ni)
        self.assertNotIn(f"write_file({self.aux.as_posix()}/GEMINI.md)", denies_ni)
        self.assertIn(f"write_file({self.aux.as_posix()}/.agents/rules/agent-permission.md)", denies_ni)
        self.assertIn(f"write_file({self.aux.as_posix()}/agent-permission.toml)", denies_ni)

        # full --autonomy (protected default): keeps deny + read_url allowlist, drops command allow & ask
        cfg_full = self.cfg(
            mode="full", workspaces=["."], domains=["api.example.org"],
            allow={"command_prefixes": [["git", "status"]], "tools": ["docs/read"]},
            deny={"command_prefixes": [["sudo"]]},
        )
        r_full = self.run_tool(GENERATE, "--config", cfg_full, "--autonomy")
        self.assertEqual(0, r_full.rc, r_full.err)
        d_full = self.parsed(r_full)
        self.assertEqual("accept-edits", d_full["agentMode"])
        self.assertEqual("always-proceed", d_full["toolPermission"])
        self.assertIs(True, d_full["enableTerminalSandbox"])
        self.assertEqual([], d_full["permissions"]["ask"])
        self.assertEqual(["read_url(api.example.org)"], d_full["permissions"]["allow"])
        self.assertIn("command(sudo)", d_full["permissions"]["deny"])
        self.assertIn(f"write_file({self.aux.as_posix()}/agent-permission.toml)", d_full["permissions"]["deny"])

        # full --autonomy with protect_control_plane = false: disables sandbox & control-plane denies
        cfg_unprot = self.cfg(
            mode="full", workspaces=["."], domains=["api.example.org"],
            deny={"command_prefixes": [["sudo"]]},
            autonomy={"protect_control_plane": False},
        )
        r_unprot = self.run_tool(GENERATE, "--config", cfg_unprot, "--autonomy")
        self.assertEqual(0, r_unprot.rc, r_unprot.err)
        d_unprot = self.parsed(r_unprot)
        self.assertEqual("accept-edits", d_unprot["agentMode"])
        self.assertEqual("always-proceed", d_unprot["toolPermission"])
        self.assertIs(False, d_unprot["enableTerminalSandbox"])
        self.assertEqual([], d_unprot["permissions"]["allow"])
        self.assertEqual([], d_unprot["permissions"]["ask"])
        self.assertEqual(["command(sudo)"], d_unprot["permissions"]["deny"])
        self.assertIn("protect_control_plane = false", r_unprot.err)

    def test_auto_mode_requests_are_refused(self):
        for label, kw in (
            ("top agentMode", {"extra_top": 'agentMode = "auto"'}),
            ("autonomy agentMode", {"autonomy": {"agentMode": "auto"}}),
            ("autonomy defaultMode", {"autonomy": {"defaultMode": "auto"}}),
        ):
            with self.subTest(label=label):
                res = self.run_tool(GENERATE, "--config", self.cfg(**kw), "--autonomy")
                self.assertNotEqual(0, res.rc)
                self.assertIn("hard rule 2", res.err)
                self.assertNotIn("Traceback", res.err)

    def test_verbose_flag_and_report_summary(self):
        cfg_path = self.cfg(allow={"paths": ["glob/**"]}, tail='[[learned_rules]]\nargv = ["git", "status"]\nexpires = 2026-12-31T23:59:59Z\n')
        brief = self.run_tool(GENERATE, "--config", cfg_path)
        full = self.run_tool(GENERATE, "--config", cfg_path, "--verbose")
        self.assertEqual(0, brief.rc)
        self.assertEqual(0, full.rc)
        self.assertEqual(section(brief.out, "JSON SNIPPET"), section(full.out, "JSON SNIPPET"))
        self.assertIn("summary:", section(brief.out, "COVERAGE REPORT"))
        self.assertNotIn("advisory:", section(brief.out, "COVERAGE REPORT"))
        self.assertIn("advisory:", section(full.out, "COVERAGE REPORT"))
        self.assertNotIn("summary:", section(full.out, "COVERAGE REPORT"))

    # --- installer preview, apply, backup, scopes & safety -------------------

    def test_installer_preview_apply_idempotency_backup_and_user_scope(self):
        self.real_cli = True
        cfg_path = self.cfg(domains=["registry.example.org"])
        prev = self.run_tool(INSTALL, "--config", cfg_path, "--scope", "user", "--autonomy")
        self.assertEqual(0, prev.rc, prev.err)
        self.assertIn("PREVIEW (no files were written", prev.out)
        self.assertIn("--apply is off by default", prev.out)
        self.assertFalse((self.home / ".gemini").exists())

        applied = self.run_tool(INSTALL, "--config", cfg_path, "--scope", "user", "--autonomy", "--apply")
        self.assertEqual(0, applied.rc, applied.err)
        self.assertIn("result: installed", applied.out)
        self.assertIn("verified: byte-for-byte readback matches", applied.out)
        self.assertNotIn("--apply is off by default", applied.out)
        dest = self.home / ".gemini" / "antigravity-cli" / SETTINGS_NAME
        self.assertIn(f"agy --settings {shlex.quote(str(dest))}", applied.out)
        self.assertTrue(dest.is_file())
        self.assertFalse((dest.parent / "settings.json").exists(), "installer must never touch settings.json")
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(dest.lstat().st_mode))
        self.assertEqual(section(applied.out, "JSON SNIPPET"), dest.read_text(encoding="utf-8"))

        # Second apply is a no-op with no backup
        again = self.run_tool(INSTALL, "--config", cfg_path, "--scope", "user", "--autonomy", "--apply")
        self.assertEqual(0, again.rc, again.err)
        self.assertIn("result: no-op", again.out)
        self.assertNotIn("--apply is off by default", again.out)
        self.assertEqual([SETTINGS_NAME], [p.name for p in dest.parent.iterdir()])

        # Differing file gets backed up before atomic replacement
        dest.write_text('{"old": true}\n', encoding="utf-8", newline="\n")
        replaced = self.run_tool(INSTALL, "--config", cfg_path, "--scope", "user", "--autonomy", "--apply")
        self.assertEqual(0, replaced.rc, replaced.err)
        self.assertIn("result: installed", replaced.out)
        baks = [p for p in dest.parent.iterdir() if p.name.endswith(".bak")]
        self.assertEqual(1, len(baks))
        self.assertEqual('{"old": true}\n', baks[0].read_text(encoding="utf-8"))

    def test_installer_project_scope_and_safety_refusals(self):
        subprocess.run(["git", "init", "-q"], cwd=self.work, env=self.env, check=True)
        cfg_path = self.cfg()
        # Config outside the current Git repo emits a gentle mismatch note under --scope project
        res = self.run_tool(INSTALL, "--config", cfg_path, "--scope", "project", "--apply", cwd=self.work)
        self.assertEqual(0, res.rc, res.err)
        self.assertIn("note: --scope project targets the current Git repository, which does not contain --config", res.out)
        self.assertIn(f"agy --settings {shlex.quote(str(self.work / '.agents' / SETTINGS_NAME))}", res.out)
        self.assertTrue((self.work / ".agents" / SETTINGS_NAME).is_file())

        # Config inside the current Git repo emits no mismatch note
        in_repo_cfg = self.work / "agent-permission.toml"
        in_repo_cfg.write_text(make_config(), encoding="utf-8", newline="\n")
        res_in = self.run_tool(INSTALL, "--config", in_repo_cfg, "--scope", "project", cwd=self.work)
        self.assertEqual(0, res_in.rc, res_in.err)
        self.assertNotIn("which does not contain --config", res_in.out)

        # Explicit --target-dir emits no project-scope mismatch note
        res_dir = self.run_tool(INSTALL, "--config", cfg_path, "--target-dir", self.target, cwd=self.work)
        self.assertEqual(0, res_dir.rc, res_dir.err)
        self.assertNotIn("which does not contain --config", res_dir.out)

        # Refuses protected settings filename in target path
        bad_dir = self.tmp / "settings.json"
        r_bad = self.run_tool(INSTALL, "--config", cfg_path, "--target-dir", bad_dir, "--apply")
        self.assertNotEqual(0, r_bad.rc)
        self.assertIn("protected", r_bad.err)

        # Missing config file gives actionable first-run guidance without echoing the path
        missing_cfg = self.work / "missing-policy.toml"
        r_missing = self.run_tool(GENERATE, "--config", missing_cfg)
        self.assertNotEqual(0, r_missing.rc)
        self.assertIn(
            'config: unreadable (file not found; copy templates/agent-permission.example.toml to '
            'agent-permission.toml and set workspaces = ["."] first)',
            r_missing.err,
        )
        self.assertNotIn("missing-policy.toml", r_missing.err)

        # Refuses config located inside .gemini directory
        gem_dir = self.tmp / ".gemini"
        gem_dir.mkdir()
        gem_cfg = gem_dir / "agent-permission.toml"
        gem_cfg.write_text(make_config(), encoding="utf-8", newline="\n")
        r_gem = self.run_tool(GENERATE, "--config", gem_cfg)
        self.assertNotEqual(0, r_gem.rc)
        self.assertIn("outside any .gemini", r_gem.err)

        # Refuses symlinked target directory
        sym = self.tmp / "sym_out"
        symlink(sym, self.work / ".agents", target_is_directory=True)
        r_sym = self.run_tool(INSTALL, "--config", cfg_path, "--target-dir", sym, "--apply")
        self.assertNotEqual(0, r_sym.rc)
        self.assertIn("refusing symlink", r_sym.err)

    # --- offline agy CLI --settings positive & negative checks ---------------

    def test_agy_cli_offline_settings_validation_when_installed(self):
        agy = find_agy()
        if not agy:
            self.skipTest("agy CLI not installed")
        env = dict(self.env)
        env["PATH"] = str(Path(agy).parent) + os.pathsep + env.get("PATH", "")

        # Positive controls: --server + -p validates --settings completely offline (~50ms, never triggers auth or prompts)
        for label, mode, flags in (
            ("normal plain", "normal", ()),
            ("normal autonomy", "normal", ("--autonomy",)),
            ("full autonomy", "full", ("--autonomy",)),
            ("strict autonomy", "strict", ("--autonomy",)),
        ):
            with self.subTest(case=label):
                cfg_path = self.cfg(
                    mode=mode, workspaces=["."], domains=["registry.example.org"],
                    allow={"command_prefixes": [["git", "status"]]},
                    deny={"command_prefixes": [["sudo"]], "paths": ["secret.txt"]},
                    cats={"delete_non_temp": {}, "git_push": {}, "external_message": {"tools": ["mcp__mail__send"]}},
                )
                out_dir = self.tmp / ("agy_ok_" + label.replace(" ", "_"))
                inst = self.run_tool(INSTALL, "--config", cfg_path, "--target-dir", out_dir, *flags, "--apply")
                self.assertEqual(0, inst.rc, inst.err)
                frag = out_dir / SETTINGS_NAME
                proc = subprocess.run(
                    [agy, "--server", "--settings", str(frag), "-p", "hi"],
                    cwd=self.work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                    encoding="utf-8",
                )
                combined = proc.stdout + proc.stderr
                self.assertNotIn("--settings", combined)
                self.assertIn("--server is only supported for interactive local sessions", combined)

        # Negative controls: agy --settings rejects bad JSON, unknown keys (including $schema) and bad enum/type values
        for label, payload, expected in (
            ("bad json", "{bad json", "must be a JSON object"),
            ("unknown key", '{"unknownKeyXyz": 1}', "unknown setting"),
            ("$schema key", json.dumps({"$schema": SCHEMA_URL}), "unknown setting"),
            ("bad agentMode", '{"agentMode": "bogus"}', "invalid value"),
            ("bad toolPermission", '{"toolPermission": "bogus"}', "invalid value"),
            ("bad sandbox type", '{"enableTerminalSandbox": "yes"}', "invalid value"),
        ):
            with self.subTest(negative=label):
                proc = subprocess.run(
                    [agy, "--server", "--settings", payload, "-p", "hi"],
                    cwd=self.work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                    encoding="utf-8",
                )
                self.assertNotEqual(0, proc.returncode)
                self.assertIn(expected, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
