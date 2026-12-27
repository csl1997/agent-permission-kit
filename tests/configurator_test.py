"""Test the offline page and its shared policy data without a JS runtime."""

from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import tomllib
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import _common as common
import codex_setup_core as wizard
import generate_antigravity as agy
import generate_claude_code as claude
import generate_codex as codex
import sync


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []
        self.scripts = {}
        self.script = None
        self.source = (ROOT / "docs/configurator.html").read_text(encoding="utf-8")
        self.feed(self.source)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs))
        if tag == "script":
            self.script = attrs.get("id", "main")
            self.scripts[self.script] = ""

    def handle_data(self, data):
        if self.script:
            self.scripts[self.script] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = None

    def attributes(self, tag):
        return [attrs for name, attrs in self.elements if name == tag]


class ConfiguratorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = Page()
        cls.model = json.loads(cls.page.scripts["model"])
        cls.targets = [a["value"] for a in cls.page.attributes("input") if a.get("type") == "checkbox" and "checked" in a]

    def test_offline_document(self):
        meta, = [a for a in self.page.attributes("meta") if "http-equiv" in a]
        self.assertEqual(meta["http-equiv"], "Content-Security-Policy")
        self.assertEqual(meta["content"], "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
        source = self.page.source.lower()
        for external in ("http:", "https:", "@import"):
            self.assertNotIn(external, source)
        for style in source.split("<style>")[1:]:
            self.assertNotIn("url(", style.split("</style>")[0])
        for tag, attrs in self.page.elements:
            self.assertNotIn(tag, {"form", "iframe", "object", "link", "base", "embed"})
            self.assertFalse({"src", "href", "srcset", "action", "poster"} & attrs.keys())
        self.assertEqual(len(self.page.attributes("script")), 2)
        script = self.page.scripts["main"]
        for sink in ("innerHTML", "insertAdjacentHTML", "document.write", "fetch(", "XMLHttpRequest",
                     "sendBeacon", "localStorage", "indexedDB", "eval(", "--autonomy"):
            self.assertNotIn(sink, script)
        # The AI handoff contains a separate post-approval command. The preview must stay read-only.
        prefix, instructions = script.split("function instructions()")
        handoff, rest = instructions.split("function clearFeedback()")
        self.assertNotIn("--apply", prefix + rest)
        self.assertIn("--apply", handoff)
        self.assertIn("URL.createObjectURL", script)
        self.assertIn(common.DEFAULT_CONFIG, script)

    def test_languages_and_controls(self):
        buttons = self.page.attributes("button")
        self.assertEqual({a["lang"] for a in buttons if "lang" in a}, {"zh-CN", "en"})
        for pair in self.model["labels"].values():
            zh, en = pair
            self.assertTrue(zh and en and en.isascii())
        ids = [a["id"] for _, a in self.page.elements if "id" in a]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue({"command", "terminal", "manual", "fallback", "feedback", "stepFeedback"} <= set(ids))
        self.assertTrue({"allowHosts", "denyHosts"} <= {a["id"] for a in self.page.attributes("textarea")})
        self.assertTrue({"coverage", "extras", "loadSteps"} <= set(ids))
        for label in self.page.attributes("label"):
            if "for" in label:
                self.assertIn(label["for"], ids)
        self.assertEqual({b["id"] for b in buttons if "disabled" in b},
                         {"copy", "download", "copyCommand", "copyAI"})

    def test_explicit_network_controls_and_handoff(self):
        modes = [a for a in self.page.attributes("input") if a.get("name") == "networkMode"]
        self.assertEqual([(a["type"], a["value"], "checked" in a) for a in modes],
                         [("radio", mode, mode == "unrestricted") for mode in common.NETWORK_MODES])
        self.assertTrue(any(a.get("id") == "allowList" and "hidden" in a for a in self.page.attributes("div")))
        script = self.page.scripts["main"]
        self.assertIn("byId('allowList').hidden = networkMode !== 'allowlist'", script)
        self.assertIn("networkMode === 'allowlist' ? domains('allowHosts') : []", script)
        self.assertIn("networkMode === 'allowlist' && !allowHosts.length", script)
        self.assertIn("'[network]', 'mode = ' + q(networkMode)", script)
        self.assertIn("if (networkMode === 'allowlist') lines.push('allowed_domains = ' + q(allowHosts))", script)
        self.assertNotIn("[always_allow]", script)
        self.assertIn("byId('toml').textContent", script.split("function instructions()")[1].split("function clearFeedback")[0])

    def test_scope_is_independent_of_the_policy_root(self):
        inputs = self.page.attributes("input")
        scopes = [a for a in inputs if a.get("name") == "scope"]
        self.assertEqual([(a["type"], a.get("value"), "checked" in a) for a in scopes],
                         [("radio", "project", True), ("radio", "user", False)])
        self.assertFalse(any(a.get("id") == "workspace" for a in inputs))
        self.assertEqual(self.model["root"], ".")
        cfg = common.parse({"mode": "normal", "workspaces": [self.model["root"]]}, str(ROOT))
        self.assertEqual(cfg.roots, [str(ROOT)])

    def test_targets_and_prefixes_match_existing_tools(self):
        platforms = [a["value"] for a in self.page.attributes("input") if a.get("type") == "checkbox"]
        self.assertCountEqual(platforms, sync.CHOICES)
        self.assertEqual(self.targets, ["codex", "claude_code"])
        catalog = self.model["platforms"]
        self.assertEqual({k: v["installer"] for k,v in catalog.items() if "installer" in v}, sync.AUTOMATED)
        self.assertEqual({k: v["guide"] for k,v in catalog.items() if "guide" in v}, sync.MANUAL_GUIDES)
        expected = {key: [list(argv) for argv in group] for key, group in wizard.PREFIXES.items() if key != "probe"}
        expected.update(network_download=[["curl"], ["wget"]], git_reset_hard=[["git", "reset", "--hard"]])
        self.assertEqual(self.model["prefixes"], expected)
        self.assertEqual(set(self.model["labels"]), set(common.BUILTIN) | set(expected))
        self.assertEqual(len(self.model["labels"]), 8)

    def test_extended_prefixes_generate_ask_or_deny(self):
        now = datetime.now(timezone.utc)
        for key in ("network_download", "git_reset_hard"):
            commands = self.model["prefixes"][key]
            for block in (False, True):
                with self.subTest(key=key, block=block):
                    data = {"mode": "normal", "workspaces": ["."],
                            "dangerous_categories": {key: {"matchers": {"command_prefixes": commands}}}}
                    if block:
                        data["always_deny"] = {"categories": [key], "command_prefixes": commands}
                    cfg = common.parse(data, str(ROOT))
                    expected = {tuple(argv): "forbidden" if block else "prompt" for argv in commands}
                    self.assertEqual(codex.translate(cfg, now).decisions, expected)
                    rules = json.loads(claude.translate(cfg, now).snippet)["permissions"]
                    self.assertCountEqual(rules["deny" if block else "ask"], [claude.bash_entry(p) for p in expected])
                    self.assertFalse(rules.get("allow"))

    def test_exact_hosts_agree_with_parser_and_generators(self):
        pattern = re.compile(self.model["patterns"]["host"])
        good = ["docs.example.org", "API-1.example.org", "a" * 63 + ".org"]
        bad = ["localhost", "*.example.org", "bad..org", "-bad.org", "bad-.org", "x.org:80",
               "x.org/path", "127.0.0.1", "a.123", "a_b.org", "a." + "b" * 64, "ab." * 85 + "org"]
        for host in good + bad:
            with self.subTest(host=host):
                errors = []
                valid = bool(common.hosts([host], "domains", errors))
                self.assertEqual(valid, host in good)
                self.assertEqual(bool(pattern.fullmatch(host)), valid)
        data = tomllib.loads('mode = "normal"\nworkspaces = ["~/project"]\n'
                             '[network]\nmode = "allowlist"\nallowed_domains = ["docs.example.org"]\n'
                             '[always_deny]\ndomains = ["ads.example.org"]\ncommand_prefixes = [["curl"]]')
        cfg = common.parse(data, str(ROOT))
        now = datetime.now(timezone.utc)
        result = codex.translate(cfg, now)
        profile = tomllib.loads(result.snippet)["permissions"][codex.PROFILE]
        self.assertEqual(profile["network"]["domains"], {"docs.example.org": "allow", "ads.example.org": "deny"})
        self.assertEqual(result.decisions, {("curl",): "forbidden"})
        rules = json.loads(claude.translate(cfg, now).snippet)["permissions"]
        self.assertNotIn("WebFetch(domain:docs.example.org)", rules["allow"])
        sandbox = json.loads(claude.translate(cfg, now, autonomy=True).snippet)["sandbox"]
        self.assertEqual({"allowedDomains": ["docs.example.org"]}, sandbox["network"])
        self.assertIn("WebFetch(domain:ads.example.org)", rules["deny"])
        self.assertIn("Bash(curl *)", rules["deny"])
        rules = json.loads(agy.translate(cfg, now).snippet)["permissions"]
        self.assertEqual(rules["allow"], ["read_url(docs.example.org)"])
        self.assertCountEqual(rules["deny"], ["read_url(ads.example.org)", "execute_url(ads.example.org)", "command(curl)"])

    def test_extra_entry_validation_and_platform_coverage(self):
        prefix = re.compile(self.model["patterns"]["prefix"])
        mcp = re.compile(self.model["patterns"]["mcp"])
        for bad in ("npm publish; ls", "a | b", "a\nb", "a --force", "$(id)", "x *"):
            self.assertIsNone(prefix.fullmatch(bad))
        for bad in ("mcp__bank__*", "mcp__bad", 'mcp__a__b")', "mcp__a__b/c"):
            self.assertIsNone(mcp.fullmatch(bad))
        groups = [
            ("command_prefixes", ["npm", "publish"]), ("command_prefixes", ["git", "tag"]),
            ("tools", "mcp__mail__send"), ("tools", "mcp__bank__pay"),
            ("paths", "scratch/*.tmp"), ("paths", "discard"),
        ]
        for field, value in groups:
            if field == "tools":
                self.assertTrue(mcp.fullmatch(value))
            if field == "command_prefixes":
                self.assertTrue(prefix.fullmatch(" ".join(value)))
        data = {"mode": "normal", "workspaces": [self.model["root"]], "temp_file_patterns": [".apk-tmp/**", ".tmp/**"],
                "dangerous_categories": {f"custom_{i}": {"matchers": {k: [v]}} for i,(k,v) in enumerate(groups, 1)},
                "always_deny": {k: [v] for k,v in groups[1::2]}}
        cfg = common.parse(data, "/project")
        now = datetime.now(timezone.utc)
        self.assertEqual(codex.translate(cfg, now).decisions, {("npm","publish"): "prompt", ("git","tag"): "forbidden"})
        rules = json.loads(claude.translate(cfg, now).snippet)["permissions"]
        self.assertIn("mcp__mail__send", rules["ask"])
        self.assertIn("mcp__bank__pay", rules["deny"])
        self.assertIn("Edit(//project/scratch/*.tmp)", rules["ask"])
        rules = json.loads(agy.translate(cfg, now).snippet)["permissions"]
        self.assertCountEqual(rules["ask"], ["command(npm publish)", "mcp(mail/send)"])
        self.assertCountEqual(rules["deny"], ["command(git tag)", "mcp(bank/pay)",
                                             "read_file(/project/discard)", "write_file(/project/discard)"])
        protected = json.loads(agy.translate(cfg, now, autonomy=True).snippet)["permissions"]
        self.assertIn("write_file(/project/agent-permission.toml)", protected["deny"])

    def test_temp_patterns_stay_in_a_relative_subfolder(self):
        pattern = re.compile(self.model["patterns"]["temp"])
        now = datetime.now(timezone.utc)
        for value in (".apk-tmp/**", ".tmp/**", ".apk-tmp/*.tmp", "scratch/**", "scratch/run/*.log"):
            self.assertIsNotNone(pattern.fullmatch(value), value)
            # Declaring a disposable area alone must not turn off delete prompts.
            cfg = common.parse({"mode": "normal", "workspaces": ["."], "temp_file_patterns": [value],
                                "dangerous_categories": {"delete_non_temp": {}}}, str(ROOT))
            self.assertEqual(codex.translate(cfg, now).decisions[("rm",)], "prompt")
            self.assertIn("Bash(rm *)", json.loads(claude.translate(cfg, now).snippet)["permissions"]["ask"])
        for value in ("**", "*.tmp", "../**", "a/../**", "a//**", "/tmp/**", "C:/tmp/**",
                      ".codex/**", ".git/**", "a\t/**", "a\n/**", "x/**/b", 'x"/**'):
            self.assertIsNone(pattern.fullmatch(value), value)

    def test_preset_contract(self):
        presets = self.model["presets"]
        self.assertCountEqual([a["data-preset"] for a in self.page.attributes("button") if "data-preset" in a],
                              ["basic", "guarded", "full"])
        self.assertEqual(set(presets), {"basic", "guarded", "full"})
        for name, defaults in (("basic", wizard.DEFAULTS), ("guarded", wizard.GUARDED), ("full", {})):
            preset = presets[name]
            self.assertEqual(preset["mode"], "full" if name == "full" else "normal")
            for action in ("ask", "deny"):
                self.assertEqual(preset[action], [k for k, v in defaults.items() if v == action])

    def test_preset_data_against_all_native_generators(self):
        # Use the reference Python wizard for the contract. Browser exports are checked separately.
        now = datetime.now(timezone.utc)
        for name, preset in self.model["presets"].items():
            with self.subTest(preset=name):
                choices = dict.fromkeys(wizard.CATEGORIES, "inherit")
                for action in ("ask", "deny"):
                    choices.update(dict.fromkeys(preset[action], action))
                if preset["mode"] == "full":
                    choices.update(dict.fromkeys(common.BUILTIN, "ask"))  # retained for reporting
                data = tomllib.loads(wizard.policy(SimpleNamespace(kind="project"), choices, {}))
                data.update(mode=preset["mode"], sync_targets=self.targets, temp_file_patterns=[])
                cfg = common.parse(data, str(ROOT))
                decisions = codex.translate(cfg, now).decisions
                permissions = json.loads(claude.translate(cfg, now).snippet).get("permissions", {})
                agy_rules = json.loads(agy.translate(cfg, now).snippet)["permissions"]
                expected = {tuple(argv) for group in common.BUILTIN_PREFIXES.values() for argv in group}
                if name == "full":
                    self.assertFalse(decisions)
                    self.assertFalse(any(permissions.values()))
                    self.assertFalse(any(agy_rules.values()))
                else:
                    self.assertEqual(decisions, dict.fromkeys(expected, "forbidden" if name == "guarded" else "prompt"))
                    self.assertCountEqual(permissions["deny" if name == "guarded" else "ask"],
                                          [claude.bash_entry(argv) for argv in expected])
                    self.assertFalse(permissions.get("allow"))
                    self.assertCountEqual(agy_rules["deny" if name == "guarded" else "ask"],
                                          [agy.cmd_entry(p) for p in expected])
                    self.assertFalse(agy_rules["allow"])


if __name__ == "__main__":
    unittest.main()
