"""Behavior of the offline doctor in private, disposable homes and repositories."""

from contextlib import chdir
from html import unescape
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

if __package__:
    from .cli_runner import run_cli
else:
    from cli_runner import run_cli

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import doctor  # noqa: E402

SAMPLE = f"sample_{uuid4().hex}"
POLICY = f"""mode = "normal"
workspaces = ["."]
[always_allow]
command_prefixes = [["git", "status"], ["echo", "{SAMPLE}"]]
[dangerous_categories.delete_non_temp]
[dangerous_categories.git_push]
"""
RULES = doctor.codex.RULES_NAME
CODEX_CONFIG = "agent-permission-kit.config.toml"
CLAUDE = doctor.claude.SETTINGS_NAME
AGY = doctor.agy.SETTINGS_NAME


def prefix(*words, decision):
    return f'prefix_rule(pattern = {json.dumps(words)}, decision = "{decision}")\n'


def sensitive():
    return {**dict.fromkeys(("command", "token", "url"), SAMPLE), "args": [SAMPLE],
            "env": {"PRIVATE": SAMPLE}, "headers": dict.fromkeys(("Authorization",), SAMPLE)}


def settings(**perms):
    return {"permissions": perms, **sensitive()}


def states(report):
    return {(t["platform"], t["scope"]): t["status"] for t in report["drift"]["targets"]}


class DoctorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="doctor-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home, self.repo = self.root / "home", self.root / "fake repo"
        self.home.mkdir(mode=0o700)
        self.repo.mkdir(mode=0o700)
        if os.name == "posix":
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "PATH": "", "PYTHONUTF8": "1",
                    "TMPDIR": str(self.root), "TEMP": str(self.root), "TMP": str(self.root)}
        if "SystemRoot" in os.environ:
            self.env["SystemRoot"] = os.environ["SystemRoot"]
        self.policy = self.repo / "agent-permission.toml"
        self.config = ("--config", self.policy)
        self.user_agy = self.home / ".gemini/antigravity-cli"
        self.html = self.root / f"{SAMPLE}.html"

    @staticmethod
    def put(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, dict):
            content = json.dumps(content)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def snapshot(self):
        return {p: (p.lstat().st_mtime_ns, p.read_bytes() if not p.is_symlink() and p.is_file() else None)
                for p in [self.root, *self.root.rglob("*")]}

    def redacted(self, text):
        for private in (SAMPLE, str(self.root), "prefix_rule(", "Bash(", "command(", "write_file(",
                        "Authorization", "sample.tmp", "origin main", "Traceback"):
            self.assertNotIn(private, text)

    def cli(self, *args, success=True, export=False, cwd=None, audit=False):
        before = self.snapshot()
        cmd = [sys.executable, "-B"]
        if audit:
            cmd += ["-c", AUDIT]
        cmd += [str(TOOLS / "doctor.py")]
        if not cwd:
            cmd += ["--repo", str(self.repo)]
        if export:
            cmd += ["--html", str(self.html)]
        if audit or "PYTHONIOENCODING" in self.env or getattr(self, "real_cli", False):
            result = subprocess.run([*cmd, *args], cwd=cwd or self.root, env=self.env, stdin=subprocess.DEVNULL,
                                    capture_output=True, encoding="utf-8", timeout=15)
        else:
            result = run_cli(*cmd[2:], *args, cwd=cwd or self.root, env=self.env, text=True)
        self.redacted(result.stdout + result.stderr)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(result.stderr)
            self.assertEqual(result.stdout, "")
        after = self.snapshot()
        if export:
            self.redacted(self.html.read_text(encoding="utf-8"))
            after.pop(self.html)
            del after[self.root], before[self.root]
        self.assertEqual(before, after)
        return result.stdout if success else result.stderr

    def report(self, *args, **kwargs):
        return json.loads(self.cli("--json", *args, **kwargs))

    def test_empty_and_no_implicit_drift_even_with_policy(self):
        self.put(self.policy, POLICY)
        report = self.report(cwd=self.repo)
        self.assertEqual(report, self.report())
        self.assertTrue(report["static_only"])
        self.assertEqual(report["drift"], {"enabled": False, "targets": []})
        self.assertEqual(report["summary"], {"routine_interrupted": 0, "dangerous_unprotected": 18,
                                             "unknown": 0, "broad_warnings": 0, "drift": {}})
        for name, platform in report["platforms"].items():
            if name == "hermes":
                self.assertEqual(platform["status"], "missing")
                self.assertEqual(platform["snapshot_status"], {"~": "missing", "<repo>": "missing"})
                continue
            self.assertEqual(set(platform["samples"].values()), {"unmatched"})
            self.assertTrue(set(("git status", "git add", "python3 -m unittest", "npm test", "Read", "Write",
                                 "rm", "rmdir", "unlink", "git clean", "git rm", "git push"))
                            <= platform["samples"].keys())

    @unittest.skipUnless(os.name == "posix", "requires POSIX links")
    def test_antigravity_migration_link_is_informational(self):
        current = self.put(self.home / ".gemini/config/mcp_config.json", {"mcpServers": {"shared": sensitive()}})
        self.put(self.repo / ".agents/mcp_config.json", {"mcpServers": {"shared": {}, "local": sensitive()}})
        label = "~/.gemini/antigravity/mcp_config.json"
        old = self.home / label[2:]
        old.parent.mkdir()
        for target in (current, "../config/mcp_config.json"):
            with self.subTest(absolute=os.path.isabs(target)):
                old.symlink_to(target)
                agy = self.report(audit=True)["platforms"]["antigravity"]
                self.assertEqual("found", agy["status"])
                self.assertEqual(["local", "shared"], agy["mcp_servers"])
                self.assertEqual("legacy_link", next(r["status"] for r in agy["files"] if r["path"] == label))
                text = self.cli("--lang", "zh", audit=True)
                self.assertNotIn("盘点不完整", text)
                self.assertNotIn(label, text)
            old.unlink()
        old.symlink_to(self.put(self.root / SAMPLE, {"mcpServers": {SAMPLE: {}}}))
        text = self.cli(audit=True)
        self.assertIn("Antigravity · Incomplete scan", text)
        self.assertIn(label + " skipped", text)

    def test_four_platforms_mcp_and_redaction_every_format(self):
        self.real_cli = True
        self.put(self.policy, POLICY)
        self.put(self.home / ".codex/config.toml", f'[mcp_servers."@scope/name"]\ncommand = "{SAMPLE}"')
        self.put(self.repo / ".codex/config.toml", f'[mcp_servers.local]\nargs = ["{SAMPLE}"]')
        self.put(self.repo / ".codex/rules" / f"{SAMPLE}.rules", prefix(SAMPLE, decision="allow") +
                 prefix("git", "push", decision="prompt"))
        self.put(self.home / ".claude/settings.json", settings(defaultMode=SAMPLE, allow=[f"Bash(echo {SAMPLE})"]))
        self.put(self.home / ".claude.json", {"mcpServers": {"abc": sensitive()}, "projects": {
            str(self.repo): {"mcpServers": {"project_name": sensitive()}},
            str(self.root): {"mcpServers": {SAMPLE: sensitive()}}}})
        self.put(self.repo / ".mcp.json", {"mcpServers": {"xyz": sensitive(),
                                                           f"label {self.root.as_posix()}": sensitive(),
                                                           f"local:{self.root.as_posix()}": sensitive()}})
        self.put(self.user_agy / "settings.json", {**settings(deny=[f"command(echo {SAMPLE})"]), "agentMode": SAMPLE})
        self.put(self.home / ".gemini/antigravity/mcp_config.json", {"mcpServers": {"xyz": sensitive()}})
        self.put(self.home / ".hermes/config.yaml", f"""approvals:
  mode: smart
  deny: ["{SAMPLE}", "git push"]
mcp_servers:
  hermes_tool:
    command: {SAMPLE}
""")
        persona = f"中文 {SAMPLE} <!-- shared:hard-rules:start -->"
        self.put(self.home / doctor.inventory.HERMES_PERSONA, persona)
        report = self.report(*self.config, export=True)
        platforms = report["platforms"]
        for key, names in (("codex", ["@scope/name", "local"]), ("claude_code", ["abc", "project_name", "xyz"]),
                           ("antigravity", ["xyz"]), ("hermes", ["hermes_tool"])):
            self.assertEqual(platforms[key]["mcp_servers"], names)
            self.assertEqual(platforms[key]["default"], "inherit")
        self.assertIn("desktop App", platforms["antigravity"]["note"])
        hermes = platforms["hermes"]
        self.assertEqual(hermes["status"], "found")
        self.assertNotIn("samples", hermes)
        config, info = hermes["files"][:2]
        self.assertEqual((config["mode"], config["deny"]), ("smart", 2))
        self.assertEqual((info["characters"], info["bytes"], info["kit_marker"]),
                         (len(persona), len(persona.encode()), True))
        html = self.html.read_text(encoding="utf-8")
        for label in ("default-src 'none'", 'lang="en"', "Static agy CLI", "Static snapshot only", "No protection",
                      "tools/sync.py", "not_installed", "Offline report"):
            self.assertIn(label, html)
        for forbidden in ("<script", "src=", "href=", "hermes_tool", "project_name", "@scope/name"):
            self.assertNotIn(forbidden, html)
        for name in ("Codex", "Claude Code", "Antigravity"):
            self.assertIn(f'<th scope="col">{name}</th>', html)
        self.assertIn('<span class="neutral">—</span>', html)
        self.html = self.root / "zh.html"
        text = self.cli(*self.config, "--lang", "zh", export=True)
        self.assertIn("@scope/name", text)
        self.assertIn("default: inherit", text)
        for output in (text, self.html.read_text(encoding="utf-8")):
            for message in ("仅静态检查 agy CLI", "桌面 App", "GUI 预设", "未验证平台运行时行为",
                            "策略漂移", "kit 标记", "smart", "deny 2"):
                self.assertIn(message, output)
        self.assertIn("Runtime behavior is unverified", self.cli(*self.config))

    def test_codex_literal_multiline_and_strictest_across_scopes(self):
        self.put(self.home / ".codex/rules/a.rules", prefix("git", decision="allow") +
                 prefix("rm", decision="allow") + prefix("git", "push", decision="forbidden") +
                 prefix("cat", decision="prompt"))
        self.put(self.repo / ".codex/rules/b.rules", """# a multiline rule
prefix_rule(
    decision='prompt',
    pattern=['git', 'push'],
)
""" + prefix("git", "add", decision="prompt") + prefix("git", "add", decision="allow") +
                 prefix("git", "cleaner", decision="forbidden") + prefix("git", "push", decision="allow"))
        report = self.report()
        codex = report["platforms"]["codex"]
        self.assertEqual(codex["broad"], ["git"])
        self.assertEqual(codex["dangerous_allows"], ["git clean", "git push", "git rm", "rm"])
        samples = codex["samples"]
        self.assertEqual([samples[s] for s in ("git status", "git add", "git push", "Read", "git clean", "rmdir")],
                         ["allow", "prompt", "forbidden", "prompt", "allow", "unmatched"])
        self.assertEqual(codex["summary"], {"routine_interrupted": 2, "dangerous_unprotected": 5, "unknown": 0})
        self.assertEqual(report["summary"]["dangerous_unprotected"], 17)
        self.assertEqual(self.report("--scope", "project")["platforms"]["codex"]["samples"]["git push"], "prompt")
        self.assertEqual(self.report("--scope", "user")["platforms"]["codex"]["samples"]["git add"], "allow")

    def test_codex_metadata_is_validated_but_not_used_as_rules_or_echoed(self):
        rule = f"""prefix_rule(
    pattern=["git", "push"], decision="prompt",
    justification="{SAMPLE}",
    match=["git push {SAMPLE}", ["git", "push", "{SAMPLE}"]],
    not_match=["git status"],
)
prefix_rule(pattern=["rm"], match=[], not_match=[], decision="forbidden")
"""
        self.put(self.home / ".codex/rules/default.rules", rule)
        codex = self.report()["platforms"]["codex"]
        self.assertEqual(codex["summary"]["unknown"], 0)
        self.assertEqual(codex["samples"]["git push"], "prompt")
        self.assertEqual(codex["samples"]["rm"], "forbidden")
        self.assertEqual(codex["samples"]["git status"], "unmatched")
        self.cli(export=True, audit=True)
        rules, _, _ = self.artifacts()
        self.put(rules, rule)
        self.assertEqual(states(self.report(*self.config))["codex", "project"], "drifted")

    def test_codex_metadata_rejects_nonliteral_or_unknown_arguments(self):
        for extra in ('other="text"', 'justification="a", justification="b"', 'decision="allow"',
                      'justification="a" + "b"', 'justification="a\\nb"', 'justification=1',
                      'match="rm"', 'match=[name]', 'not_match=[["a", 1]]', 'match=["a\\tb"]',
                      'match=[["a", ["b"]]]', 'not_match=[run()]', '**{"match": []}'):
            with self.subTest(extra=extra):
                self.put(self.home / ".codex/rules/default.rules",
                         f'prefix_rule(pattern=["rm"], decision="prompt", {extra}) # {SAMPLE}')
                codex = self.report()["platforms"]["codex"]
                self.assertEqual(set(codex["samples"].values()), {"unknown"})
                self.assertIn("unparsed", {row["status"] for row in codex["files"]})

    def test_complex_or_malformed_rules_are_unknown_never_executed(self):
        for body in (f'open("{SAMPLE}", "w")', "def f():\n    pass\nf()", "prefix_rule(",
                     'prefix_rule(pattern=["rm" + "dir"], decision="allow")',
                     'prefix_rule(pattern=[["git", "rm"]], decision="prompt")',
                     'prefix_rule("extra", pattern=["git"], decision="prompt")',
                     'prefix_rule(pattern=["git", ["push", "rm"]], decision="prompt", match=[])',
                     'prefix_rule(pattern=["git"], decision="new")',
                     'prefix_rule(pattern=["\\q"], decision="prompt")', "x = " + "[" * 300):
            with self.subTest(kind=body[:8]):
                self.put(self.repo / ".codex/rules/test.rules", prefix("rm", decision="forbidden") +
                         body + f" # {SAMPLE}")
                codex = self.report()["platforms"]["codex"]
                self.assertEqual(set(codex["samples"].values()), {"unknown"})
                self.assertIn("unparsed", {row["status"] for row in codex["files"]})
                self.assertEqual(codex["summary"]["dangerous_unprotected"], 0)

    def test_codex_document_sample_with_escaped_newlines(self):
        argv = doctor.rules.codex_rule_check.SHELL_WRITE
        self.put(self.repo / ".codex/rules/document.rules", prefix(*argv, decision="prompt"))
        self.assertEqual(self.report()["platforms"]["codex"]["samples"]["Write"], "prompt")
        self.assertNotIn(argv[0], self.cli())

    def test_detected_modes_use_only_inventory_labels_in_text_and_html(self):
        self.put(self.home / ".claude/settings.json", settings(defaultMode="manual"))
        self.put(self.repo / ".claude/settings.local.json", settings())
        self.put(self.repo / ".claude" / CLAUDE, settings(defaultMode=SAMPLE))
        self.put(self.user_agy / "settings.json", {**settings(), "agentMode": SAMPLE})
        self.put(self.repo / ".agents" / AGY, {**settings(), "agentMode": "accept-edits"})
        for lang, label in (("en", "Detected mode"), ("zh", "检测到模式")):
            self.html = self.root / f"{lang}.html"
            text = self.cli("--lang", lang, export=True)
            for output in (text, unescape(self.html.read_text(encoding="utf-8"))):
                self.redacted(output)
                self.assertEqual(output.count(label), 4)
                self.assertIn(f"Claude Code · {label} · ~/.claude/settings.json manual", output)
                self.assertIn(f"Claude Code · {label} · <repo>/.claude/{CLAUDE} unknown", output)
                self.assertIn(f"Antigravity · {label} · ~/.gemini/antigravity-cli/settings.json unknown", output)
                self.assertIn(f"Antigravity · {label} · <repo>/.agents/{AGY} accept-edits", output)

    def test_claude_settings_local_and_both_fragment_layers(self):
        self.put(self.home / ".claude/settings.json", settings(allow=["Bash(*)"], defaultMode="bypassPermissions"))
        self.put(self.repo / ".claude/settings.json", settings(ask=["Bash(git *)"]))
        self.put(self.repo / ".claude/settings.local.json", settings(deny=["Bash(git push *)", "Read"]))
        self.put(self.home / ".claude" / CLAUDE, settings(ask=["Bash(unlink *)"]))
        self.put(self.repo / ".claude" / CLAUDE, settings(deny=["Bash(rm *)"], allow=["Bash(git push *)"]))
        claude = self.report()["platforms"]["claude_code"]
        self.assertEqual(claude["broad"], ["Bash", "bypassPermissions"])
        self.assertEqual(claude["without_fragments"]["rm"], "allow")
        self.assertEqual([claude["samples"][s] for s in ("rm", "unlink", "git status", "git push", "Read", "npm test")],
                         ["deny", "ask", "ask", "deny", "deny", "allow"])
        self.assertEqual(claude["summary"]["dangerous_unprotected"], 1)
        self.assertIn("simulated", self.cli())

    def test_agy_token_path_and_mcp_precedence(self):
        self.put(self.user_agy / "settings.json", settings(allow=["command(*)", "mcp(*)", "write_file(*)"],
                 ask=["command(rm)", "command(git)", "write_file(README.md)", "mcp(docs/*)"]))
        self.put(self.user_agy / AGY, settings(deny=["command(git push)", "command(unlink)",
                                                     "read_file(README.md.bak)"]))
        self.put(self.repo / ".agents" / AGY, settings(allow=["command(git push)", "command(rm)"],
                 deny=["mcp(docs/read_page)", f"write_file({self.repo.as_posix()})"]))
        agy = self.report()["platforms"]["antigravity"]
        self.assertEqual(agy["broad"], ["command", "mcp", "write_file"])
        before, after = agy["without_fragments"], agy["samples"]
        self.assertEqual([before[s] for s in ("git push", "Write", doctor.rules.MCP)], ["ask"] * 3)
        self.assertEqual([after[s] for s in ("rm", "rmdir", "unlink", "git push", "git add", "Write", "Read",
                                             doctor.rules.MCP)],
                         ["ask", "allow", "deny", "deny", "ask", "deny", "unmatched", "deny"])
        self.assertEqual(agy["summary"], {"routine_interrupted": 4, "dangerous_unprotected": 1, "unknown": 0})
        self.assertIn("Broad permissions", self.cli())
        self.assertEqual(self.report("--scope", "project")["platforms"]["antigravity"]["samples"]["git push"], "allow")
        self.assertEqual(self.report("--scope", "user")["platforms"]["antigravity"]["samples"]["Write"], "ask")

    def test_agy_unsupported_regex_does_not_override_known_deny(self):
        self.put(self.user_agy / "settings.json", settings(deny=[f"command(regex:{SAMPLE})", "command(rm)"],
                                                         allow=["command(*)"]))
        samples = self.report()["platforms"]["antigravity"]["samples"]
        self.assertEqual(samples["rm"], "deny")
        self.assertEqual(samples["git push"], "unknown")
        self.assertEqual(samples["Read"], "unmatched")

    def artifacts(self, scope="project", autonomy=False, target=None):
        """Prepare an install with the public generators, independently of doctor."""
        self.put(self.policy, POLICY)
        root = self.home if scope == "user" else self.repo
        rules = (target or root / ".codex/rules") / RULES
        claude = (target or root / ".claude") / CLAUDE
        agy = (target or (self.user_agy if scope == "user" else root / ".agents")) / AGY
        destinations = (str(rules), str(rules.with_name(CODEX_CONFIG))) if autonomy else ()
        with patch.dict(os.environ, self.env, clear=True), chdir(self.repo):
            policy = str(self.policy)
            code = doctor.codex.build(policy, autonomy=autonomy, destinations=destinations)
            self.put(rules, ("# Generated at: 2026-01-01T01:02:03Z\n" + code.rules).replace("\n", "\r\n"))
            if autonomy:
                self.put(rules.with_name(CODEX_CONFIG), code.snippet)
            for module, path in ((doctor.claude, claude), (doctor.agy, agy)):
                fragment = module.build(policy, autonomy=autonomy, destination=str(path)).snippet
                self.put(path, json.dumps(json.loads(fragment), sort_keys=True, separators=(",", ":")))
        return rules, claude, agy

    def test_drift_normalized_content_and_all_default_locations(self):
        rules, claude, agy = self.artifacts()
        report = self.report(*self.config)
        self.assertEqual(report["summary"]["drift"], {"in_sync": 3, "not_installed": 5})
        self.assertEqual(report["summary"]["dangerous_unprotected"], 0)
        self.assertEqual(report["summary"]["without_fragments"]["dangerous_unprotected"], 12)
        self.assertEqual(states(report)["hermes", "project"], "not_installed")
        self.assertEqual(states(report)["hermes", "user"], "not_installed")
        self.assertIn("tools/sync.py", report["drift"]["advice"])
        for platform in ("codex", "claude_code", "antigravity"):
            self.assertEqual(states(report)[platform, "project"], "in_sync")
            self.assertEqual(states(report)[platform, "user"], "not_installed")
        self.artifacts("user")
        report = self.report(*self.config, "--scope", "user")
        self.assertEqual(report["summary"]["drift"], {"in_sync": 3, "not_installed": 1})
        self.put(rules, rules.read_bytes() + prefix("git", decision="forbidden").encode())
        self.put(claude, settings(deny=[f"Bash(echo {SAMPLE})"]))
        obj = json.loads(agy.read_bytes())
        obj["permissions"]["ask"].reverse()
        self.put(agy, obj)
        report = self.report(*self.config)
        self.assertEqual(report["summary"]["drift"], {"in_sync": 3, "drifted": 3, "not_installed": 2})
        self.assertEqual(self.report(*self.config, "--scope", "project")["summary"]["drift"],
                         {"drifted": 3, "not_installed": 1})

    def test_autonomy_uses_repo_even_from_another_cwd_and_exact_destinations(self):
        self.artifacts("user", autonomy=True)
        _, _, agy = self.artifacts(autonomy=True)
        report = self.report(*self.config, "--autonomy")
        self.assertTrue(report["drift"]["autonomy"])
        self.assertEqual(report["summary"]["drift"]["in_sync"], 6)
        self.assertEqual(self.report(*self.config)["summary"]["drift"]["drifted"], 4)
        obj = json.loads(agy.read_bytes())
        self.assertIs(obj["enableTerminalSandbox"], True)
        obj["enableTerminalSandbox"] = 1
        self.put(agy, obj)
        self.assertEqual(states(self.report(*self.config, "--autonomy"))["antigravity", "project"], "drifted")

    def codex_status(self, *extra):
        return states(self.report(*self.config, "--scope", "project", *extra))["codex", "project"]

    def test_codex_autonomy_compares_network_policy_and_toml_semantics(self):
        rules, _, _ = self.artifacts(autonomy=True)
        profile = rules.with_name(CODEX_CONFIG)
        snippet = profile.read_text(encoding="utf-8")
        self.put(profile, f"# {SAMPLE}\n" + snippet.replace(" = ", "=").replace("\n", "\r\n"))
        self.assertEqual(self.codex_status("--autonomy"), "in_sync")
        self.put(self.policy, POLICY + '\n[network]\nmode = "offline"\n')
        self.assertEqual(self.codex_status("--autonomy"), "drifted")
        self.assertEqual(self.codex_status(), "in_sync")
        self.put(self.policy, POLICY)
        for value in ("false", "1"):
            self.put(profile, snippet.replace("enabled = true", f"enabled = {value}"))
            self.assertEqual(self.codex_status("--autonomy"), "drifted")

    def test_codex_autonomy_combines_both_artifacts(self):
        rules, _, _ = self.artifacts(autonomy=True)
        profile = rules.with_name(CODEX_CONFIG)
        snippet = profile.read_bytes()
        self.assertEqual(self.codex_status("--autonomy"), "in_sync")
        profile.unlink()
        self.assertEqual(self.codex_status("--autonomy"), "drifted")
        self.assertEqual(self.codex_status(), "in_sync")
        rules.unlink()
        self.assertEqual(self.codex_status("--autonomy"), "not_installed")
        self.put(profile, snippet)
        self.assertEqual(self.codex_status("--autonomy"), "drifted")
        self.put(rules, prefix("git", decision="prompt"))
        self.assertEqual(self.codex_status("--autonomy"), "drifted")
        self.put(rules, f"prefix_rule({SAMPLE}")
        self.assertEqual(self.codex_status("--autonomy"), "unreadable")

    def test_codex_autonomy_unreadable_profile_takes_precedence(self):
        rules, _, _ = self.artifacts(autonomy=True)
        profile = rules.with_name(CODEX_CONFIG)
        for content in (f'broken = ["{SAMPLE}', b"\xff", b" " * (doctor.C.MAX_CONFIG + 1)):
            self.put(profile, content)
            self.assertEqual(self.codex_status("--autonomy"), "unreadable")
            self.assertEqual(self.codex_status(), "in_sync")
        self.put(profile, f"bad = {SAMPLE}")
        rules.unlink()
        self.assertEqual(self.codex_status("--autonomy"), "unreadable")
        self.assertIn("unreadable", self.cli(*self.config, "--autonomy", export=True))

    @unittest.skipIf(os.name == "nt", "link creation may require privileges")
    def test_codex_autonomy_refuses_linked_profile_in_custom_directory(self):
        folder = self.root / SAMPLE
        self.artifacts(autonomy=True, target=folder)
        profile = folder / CODEX_CONFIG
        target = profile.rename(self.root / "copy.toml")
        profile.symlink_to(target)
        report = self.report(*self.config, "--autonomy", "--target-dir", folder)
        self.assertEqual(states(report)["codex", "custom"], "unreadable")

    def test_target_dir_is_one_exact_directory_and_does_not_affect_inventory(self):
        folder = self.root / SAMPLE
        flags = (*self.config, "--target-dir", folder, "--autonomy")
        self.artifacts(autonomy=True, target=folder)
        report = self.report(*flags)
        self.assertEqual(report["summary"]["drift"], {"in_sync": 3, "not_installed": 1})
        self.assertEqual(report["summary"]["dangerous_unprotected"], 18)
        self.assertEqual({t["scope"] for t in report["drift"]["targets"]}, {"custom"})
        self.assertEqual(self.report(*flags, "--scope", "project")["platforms"]["hermes"]["snapshot_status"],
                         {"<repo>": "missing"})
        self.assertEqual(self.report(*flags, "--scope", "user")["summary"]["drift"], report["summary"]["drift"])

    def test_invalid_inputs_never_echo_or_export(self):
        for content in (f'mode = "{SAMPLE}"\nworkspaces = ["."]', f"bad-{SAMPLE} = [", b"\xff",
                        POLICY + "\n[autonomy]\nprotect_control_plane = 1", " " * (doctor.C.MAX_CONFIG + 1)):
            self.put(self.policy, content)
            self.assertIn("--config", self.cli(*self.config, "--html", self.html, "--json", success=False))
        for flags in (("--config", self.root / f"{SAMPLE}.toml"), ("--autonomy",), ("--target-dir", self.root),
                      ("--scope", SAMPLE), ("--lang", SAMPLE), ("--" + SAMPLE,)):
            self.cli(*flags, success=False)

    def test_corrupt_generated_files_and_persona_degrade_without_tracebacks(self):
        rules, claude, agy = self.artifacts()
        self.put(claude, f'{{"permissions": {{"deny": ["{SAMPLE}"]}}, "permissions": {{}}}}')
        self.put(agy, f'{{"permissions": {SAMPLE}')
        self.put(self.home / ".hermes/config.yaml", f'approvals:\n  mode: "{SAMPLE}')
        self.put(self.home / doctor.inventory.HERMES_PERSONA, b"\xff")
        self.put(self.home / ".codex/config.toml", f'broken = ["{SAMPLE}')
        for body in (f'prefix_rule("{SAMPLE}"', f'prefix_rule(pattern=["\\q{SAMPLE}"], decision="allow")'):
            self.put(rules, body)
            report = self.report(*self.config)
            self.assertEqual(report["summary"]["drift"]["unreadable"], 3)
            for name in ("codex", "claude_code", "antigravity"):
                self.assertEqual(set(report["platforms"][name]["samples"].values()), {"unknown"})
            self.assertEqual([r["status"] for r in report["platforms"]["hermes"]["files"]], ["manual", "unparsed", "missing", "missing"])
        self.assertIn("unreadable", self.cli(*self.config, export=True))
        self.assertIn("Incomplete scan", self.html.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "link creation may require privileges")
    def test_links_including_parents_and_hard_links(self):
        self.put(self.policy, POLICY)
        source = self.put(self.root / SAMPLE, json.dumps(settings(allow=["Bash(*)"])))
        rules = self.repo / ".codex/rules"
        rules.mkdir(parents=True)
        (rules / RULES).symlink_to(source)
        (self.repo / ".claude").mkdir()
        os.link(source, self.repo / ".claude" / CLAUDE)
        real_dir = self.root / "fragment"
        self.put(real_dir / AGY, settings(allow=["command(*)"]))
        (self.repo / ".agents").symlink_to(real_dir, target_is_directory=True)
        report = self.report(*self.config, "--scope", "project")
        self.assertEqual(report["summary"]["drift"]["unreadable"], 3)
        self.assertEqual(report["summary"]["broad_warnings"], 0)
        for name in ("codex", "antigravity", "claude_code"):
            self.assertEqual(set(report["platforms"][name]["samples"].values()), {"unknown"})
        link = self.root / "alias.toml"
        link.symlink_to(self.policy)
        self.cli("--config", link, success=False)
        os.link(self.policy, self.root / "copy.toml")
        self.cli(*self.config, success=False)

    def test_unreadable_objects_and_size_limits(self):
        paths = self.artifacts()
        for path in paths:
            self.put(path, " " * (doctor.C.MAX_RULES + 1))
        report = self.report(*self.config)
        self.assertEqual(report["summary"]["drift"]["unreadable"], 3)
        self.assertGreater(report["summary"]["unknown"], 0)
        folder = self.root / "directory"
        for name in (CLAUDE, RULES, AGY):
            (folder / name).mkdir(parents=True)
        report = self.report(*self.config, "--target-dir", folder)
        self.assertEqual(report["summary"]["drift"]["unreadable"], 3)

    def test_export_refuses_overwrites_invalid_suffix_and_settings_directories(self):
        self.put(self.html, SAMPLE)
        for path in (self.html, self.root / "output.txt", self.root / "missing/report.html"):
            self.cli("--html", path, success=False)
        for directory in (".git", ".codex", ".claude", ".agents", ".gemini", ".hermes", ".config/agent-permission"):
            folder = self.repo / directory
            folder.mkdir(parents=True)
            self.cli("--html", folder / self.html.name, success=False)
        self.env["CODEX_HOME"] = str(self.root)
        self.cli("--html", self.root / "report.html", success=False)

    @unittest.skipIf(os.name == "nt", "link creation may require privileges")
    def test_export_refuses_link_at_leaf_or_parent(self):
        self.html.symlink_to(self.root / "missing.html")
        folder = self.root / SAMPLE
        folder.symlink_to(self.repo, target_is_directory=True)
        for path in (self.html, folder / "new.html"):
            self.cli("--html", path, success=False)

    def test_stdout_and_stderr_use_utf8_even_under_ascii_default(self):
        self.env["PYTHONIOENCODING"] = "ascii"
        self.assertIn("仅静态检查", self.cli("--lang", "zh"))
        self.assertIn("无法验证", self.cli("--lang", "zh", *self.config, success=False))

    def test_audit_hook_blocks_cli_network_and_writes(self):
        self.artifacts(autonomy=True)
        self.put(self.repo / ".codex/rules/untrusted.rules", f'__import__("os").system("{SAMPLE}")')
        self.assertEqual(self.report(*self.config, "--autonomy", audit=True)["summary"]["drift"]["in_sync"], 3)
        self.cli(audit=True, export=True)


# Run the real entry point with an audit hook in an isolated child. Immediate exit
# catches forbidden attempts even if the command would swallow an ordinary exception.
AUDIT = r"""
import os, runpy, sys
sys.argv = sys.argv[1:]
review_only = "--html" not in sys.argv
def audit(event, args):
    if event.startswith(("subprocess.", "socket.", "os.spawn", "os.exec", "os.posix_spawn",
                         "os.fork", "os.system", "os.startfile")):
        os._exit(81)
    if review_only:
        if event in ("os.remove", "os.mkdir", "os.rmdir", "os.rename", "os.link", "os.symlink", "os.chmod", "os.utime"):
            os._exit(82)
        if event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
            os._exit(83)
sys.addaudithook(audit)
runpy.run_path(sys.argv[0], run_name="__main__")
"""


if __name__ == "__main__":
    unittest.main()
