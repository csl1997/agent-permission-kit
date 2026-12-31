#!/usr/bin/env python3
"""Behavior regression tests for the autonomy revision of both adapters.

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). Reuses the scratch fixtures of
generate_codex_test and generate_claude_code_test (one physically resolved
temporary directory per test, fake HOME, fake TOML); their tests are not
inherited. Each shared check runs once per platform through small hooks.
All commands, hosts and paths are fakes; nothing outside the scratch
directory is read or written.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("autonomy_revision_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import json
import os
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import generate_codex_test as CT  # noqa: E402  (module only: its test classes are not imported)
import generate_claude_code_test as CC  # noqa: E402  (module only: its test classes are not imported)

config, section, tree, rules_in, permissions = CT.config, CT.section, CT.tree, CT.rules_in, CC.permissions
MARKER = "secret_marker"
R2 = "arbitrary code execution"
R2_HEAD = "WARNING: high risk: arbitrary code execution"
ACK = "acknowledge_code_exec"
# Report lines that follow the leading summary and warnings.
TAIL = ("conflict", "category ", "not translated:", "advisory:", "learned_rules", "network.")
R2_MATCHES = (
    ["python"], ["python3"], ["node"], ["bash"], ["sh"], ["zsh"], ["npx"], ["uv", "run"], ["make"], ["perl"],
    ["ruby"], ["deno"], ["bun"], ["pwsh"], ["powershell"], ["php"], ["lua"], ["env"],
    ["python3", "-m", "pytest"], ["uv", "run", "pytest"], ["node", "fake.js"], ["make", "test"],
)
R2_CONTROLS = (["git", "status"], ["ls"], ["uv", "sync"])
DELETE_PREFIXES = (["rm"], ["rmdir"], ["unlink"], ["git", "clean"], ["git", "rm"])


def without(text, *cids):
    """Config text with the named built-in category tables removed."""
    for cid in cids:
        table = f'[dangerous_categories.{cid}]\ndescription = "Fake."\nmatchers = {CT.toml_value({})}\n'
        assert table in text, cid
        text = text.replace(table, "")
    return text


def root_warnings(report):
    return [l for l in report.splitlines() if l.startswith("WARNING:") and "workspaces[" in l]


def r2_lines(report):
    return [l for l in report.splitlines() if R2 in l]


class Shared:
    """Checks run for both platforms; hooks are defined by the concrete classes."""

    def run_text(self, text):
        return self.run_tool(self.GEN, "--config", self.cfg(text))

    def ok(self, text=None, **kw):
        result = self.run_text(config(**kw) if text is None else text)
        self.assertEqual(0, result.rc, result)
        return result

    def report(self, result):
        return section(result.out, "COVERAGE REPORT")

    def assert_leading(self, report, line):
        lines = report.splitlines()
        first_tail = next((i for i, l in enumerate(lines) if l.startswith(TAIL)), len(lines))
        self.assertLess(lines.index(line), first_tail, f"warning must lead the report: {line}")

    def test_overlap_is_reported_only_for_allows_that_stay_allowed(self):
        kept = self.report(self.ok(allow={"command_prefixes": [["rm", "-i"]]}))
        self.assertTrue(any("overlap" in l.lower() and "always_allow.command_prefixes[0]" in l
                            for l in kept.splitlines()), kept)
        # The same key is also denied, so the allow collapses into the deny and no overlap may be claimed.
        gone = self.report(self.ok(allow={"command_prefixes": [["rm", "-i"]]},
                                   deny={"command_prefixes": [["rm", "-i"]]}))
        self.assertEqual([], [l for l in gone.splitlines()
                              if "overlap" in l.lower() and "always_allow.command_prefixes[0]" in l], gone)

    # --- roots -------------------------------------------------------------------

    def test_filesystem_and_home_roots_are_accepted_with_one_leading_warning(self):
        for root in ("/", "~/"):
            with self.subTest(root=root):
                result = self.ok(workspaces=[root], deny={"paths": ["src/**"]})
                report = self.report(result)
                warnings = root_warnings(report)
                self.assertEqual(1, len(warnings), report)
                self.assertRegex(warnings[0], r"workspaces\[0\]")
                self.assert_leading(report, warnings[0])
                self.assert_root_output(result, root)
        self.assertEqual([], root_warnings(self.report(self.ok())), "an ordinary root carries no root warning")

    def test_relative_roots_resolve_lexically_against_the_config_directory(self):
        real = self.tmp / "real_target"
        real.mkdir()
        try:
            os.symlink(real, self.aux / "linked")
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("symlinks unsupported here; lexical resolution unverified")
        rels = ["rel-root", "nested/deeper", "linked"]
        result = self.ok(workspaces=rels, deny={"paths": ["docs/**"]})
        self.assert_relative_output(result, [str(self.aux / r) for r in rels])
        self.assertNotIn(str(self.work), section(result.out, self.NATIVE), "cwd is never the basis")
        self.assertNotIn(str(real), section(result.out, self.NATIVE), "symlinks are not resolved")
        lines = self.report(result).splitlines()
        for i in range(len(rels)):
            self.assertTrue(any(re.search(rf"workspaces\[{i}\]", l) and "relative" in l and "config" in l.lower()
                                for l in lines), f"basis of workspaces[{i}] must be reported")

    def test_unsafe_roots_still_fail_cleanly(self):
        bad = ("secret_marker/../x", "../secret_marker", "secret_marker/x/..", "secret_marker\\..\\x",
               "secret_marker\x01x", "secret_marker:ads", "sub/secret_marker:stream", "/fake/../secret_marker",
               "~/../secret_marker", "~/secret_marker/../x")
        for root in bad:
            with self.subTest(root=root):
                path = self.cfg(workspaces=["~/project", root])
                before = tree(self.tmp)
                result = self.run_tool(self.GEN, "--config", path)
                self.assert_clean_failure(result, secret=MARKER)
                self.assertRegex(result.err, r"workspaces\[1\]")
                self.assertEqual(before, tree(self.tmp))

    # --- conflicts ---------------------------------------------------------------

    def test_owner_allow_covering_a_builtin_prompt_wins(self):
        out = self.ok(allow={"command_prefixes": [["rm"], ["git", "push"]]})
        for argv in (["rm"], ["git", "push"]):
            self.assertIn(self.key(argv), self.decisions(out, "allow"), argv)
            self.assertNotIn(self.key(argv), self.decisions(out, "prompt"), argv)
        for argv in (["rmdir"], ["unlink"], ["git", "clean"], ["git", "rm"]):
            self.assertIn(self.key(argv), self.decisions(out, "prompt"), "uncovered defaults stay")
        broad = self.ok(allow={"command_prefixes": [["git"]]})
        self.assertIn(self.key(["git"]), self.decisions(broad, "allow"))
        for argv in (["git", "push"], ["git", "clean"], ["git", "rm"]):
            self.assertNotIn(self.key(argv), self.decisions(broad, "prompt"), f"explicit git covers {argv}")
            self.assertNotIn(self.key(argv), self.decisions(broad, "deny"), argv)
        self.assertIn(self.key(["rm"]), self.decisions(broad, "prompt"))

    def test_deny_still_wins_over_a_covering_allow(self):
        out = self.ok(allow={"command_prefixes": [["git"], ["rm"]]}, deny={"command_prefixes": [["git", "push"], ["rm"]]})
        self.assertIn(self.key(["git", "push"]), self.decisions(out, "deny"))
        self.assertIn(self.key(["rm"]), self.decisions(out, "deny"))
        self.assertNotIn(self.key(["rm"]), self.decisions(out, "allow"))

    def test_narrower_or_non_token_allow_keeps_the_broad_prompt(self):
        out = self.ok(allow={"command_prefixes": [["rm", "-i"], ["git", "pu"]]})
        for argv in (["rm"], ["git", "push"]):
            self.assertIn(self.key(argv), self.decisions(out, "prompt"), argv)
            self.assertNotIn(self.key(argv), self.decisions(out, "allow"), argv)

    # --- built-in categories -----------------------------------------------------

    def test_omitted_builtin_categories_remove_their_defaults(self):
        partial = self.ok(without(config(), "delete_non_temp"))
        prompts = self.decisions(partial, "prompt")
        for argv in DELETE_PREFIXES:
            self.assertNotIn(self.key(argv), prompts, argv)
        self.assertIn(self.key(["git", "push"]), prompts)
        self.assertFalse(any(l.startswith("category delete_non_temp") for l in self.report(partial).splitlines()))
        custom = self.ok(without(config(cats={"fake_deploy": {"command_prefixes": [["fakedeploy"]]}}),
                                 "delete_non_temp", "git_push", "external_message"))
        self.assertEqual({self.key(["fakedeploy"])}, self.decisions(custom, "prompt"))
        empty = self.ok(without(config(), *CT.G.BUILTIN))
        self.assertNotIn("dangerous_categories", empty.err)
        self.assertEqual(set(), self.decisions(empty, "prompt"), "an omitted table defaults to empty")
        for mode in ("strict", "normal"):
            self.assertEqual(set(), self.decisions(self.ok(without(config(mode=mode), *CT.G.BUILTIN)), "prompt"), mode)

    # --- R2 high-risk code execution ---------------------------------------------

    def r2_config(self, ack=None, **kw):
        text = config(**kw)
        return text if ack is None else f"{ACK} = {ack}\n" + text

    def test_code_execution_allows_share_one_leading_warning(self):
        prefixes = [*R2_CONTROLS[:2], *R2_MATCHES, R2_CONTROLS[2]]
        matches = range(2, 2 + len(R2_MATCHES))
        result = self.ok(self.r2_config(allow={"command_prefixes": prefixes}))
        report = self.report(result)
        heads = [l for l in report.splitlines() if l.startswith(R2_HEAD)]
        self.assertEqual(1, len(heads), report)
        self.assertEqual(1, sum(l.startswith("WARNING:") for l in r2_lines(report)), "one consolidated warning")
        self.assert_leading(report, heads[0])
        text = "\n".join(r2_lines(report))
        for i in matches:
            self.assertRegex(text, rf"always_allow\.command_prefixes\[{i}\]", prefixes[i])
        for i in (0, 1, len(prefixes) - 1):
            self.assertNotRegex(text, rf"always_allow\.command_prefixes\[{i}\]", prefixes[i])
        self.assertNotIn(R2, result.err, "R2 is not duplicated on the stderr stream")
        for argv in prefixes:
            self.assertIn(self.key(argv), self.decisions(result, "allow"), "rules are not modified")

    def test_controls_deny_and_category_matchers_raise_no_code_execution_warning(self):
        for kw in ({"allow": {"command_prefixes": list(R2_CONTROLS)}},
                   {"deny": {"command_prefixes": [["python"], ["uv", "run"]]}},
                   {"cats": {"fake_exec": {"command_prefixes": [["bash"], ["env"]]}}}, {}):
            with self.subTest(kw=kw):
                result = self.ok(**kw)
                self.assertEqual([], r2_lines(self.report(result)))
                self.assertNotIn(R2, result.err)

    def test_acknowledge_code_exec_silences_only_the_code_execution_warning(self):
        kw = {"workspaces": ["/"], "allow": {"command_prefixes": [["python"], ["fakecli"]]}}
        plain = self.ok(self.r2_config(**kw))
        acked = self.ok(self.r2_config(ack="true", **kw))
        explicit_false = self.ok(self.r2_config(ack="false", **kw))
        self.assertTrue(r2_lines(self.report(plain)))
        self.assertEqual([], r2_lines(self.report(acked)))
        self.assertEqual(self.report(plain), self.report(explicit_false))
        self.assertEqual([l for l in self.report(plain).splitlines() if R2 not in l], self.report(acked).splitlines(),
                         "everything else in the report is unchanged")
        self.assertEqual(1, len(root_warnings(self.report(acked))), "the root warning is not silenced")
        self.assertEqual(section(plain.out, self.NATIVE), section(acked.out, self.NATIVE), "rules unmodified")
        self.assertEqual(plain.err, acked.err)
        for value in ('"true"', "1", "[true]", '"secret_marker"', "{ on = true }"):
            with self.subTest(value=value):
                self.assert_clean_failure(self.run_text(self.r2_config(ack=value, **kw)), secret=MARKER)

    def test_versioned_and_launcher_interpreters_raise_the_code_execution_warning(self):
        prefixes = [["python3.12"], ["py"], ["py", "-3.12", "fake.py"], ["pyfake"], ["git", "status"]]
        result = self.ok(self.r2_config(allow={"command_prefixes": prefixes}))
        report = self.report(result)
        self.assertEqual(1, sum(l.startswith(R2_HEAD) for l in report.splitlines()), report)
        text = "\n".join(r2_lines(report))
        for i in (0, 1, 2):
            self.assertRegex(text, rf"always_allow\.command_prefixes\[{i}\]", prefixes[i])
        for i in (3, 4):
            self.assertNotRegex(text, rf"always_allow\.command_prefixes\[{i}\]", prefixes[i])

    def test_denied_uv_run_removes_the_warning_for_a_broad_uv_allow(self):
        plain = self.ok(self.r2_config(allow={"command_prefixes": [["uv"]]}))
        self.assertRegex("\n".join(r2_lines(self.report(plain))), r"always_allow\.command_prefixes\[0\]")
        quiet = self.ok(self.r2_config(allow={"command_prefixes": [["uv"]]}, deny={"command_prefixes": [["uv", "run"]]}))
        self.assertEqual([], r2_lines(self.report(quiet)))
        self.assertNotIn(R2, quiet.err)
        mixed = self.ok(self.r2_config(allow={"command_prefixes": [["uv"], ["python"]]},
                                       deny={"command_prefixes": [["uv", "run"]]}))
        text = "\n".join(r2_lines(self.report(mixed)))
        self.assertNotRegex(text, r"always_allow\.command_prefixes\[0\]")
        self.assertRegex(text, r"always_allow\.command_prefixes\[1\]", "other interpreters still warn")
        narrow = self.ok(self.r2_config(allow={"command_prefixes": [["uv"]]},
                                        deny={"command_prefixes": [["uv", "run", "--example"]]}))
        report = self.report(narrow)
        self.assertEqual(1, sum(l.startswith(R2_HEAD) for l in report.splitlines()), report)
        self.assertRegex("\n".join(r2_lines(report)), r"always_allow\.command_prefixes\[0\]",
                         "a narrower deny leaves the rest of uv run allowed")

    # --- category counts ---------------------------------------------------------

    def test_category_counts_are_the_prompts_actually_emitted_after_collapse(self):
        cats = {"fake_dup": {"command_prefixes": [["fakedup"], ["fakeask"], ["fakeask"]]}}
        result = self.ok(allow={"command_prefixes": [["fakeask"]]}, deny={"command_prefixes": [["rm"], ["fakedup"]]},
                         cats=cats)
        prompts = self.decisions(result, "prompt")
        self.assertEqual({self.key(a) for a in (["rmdir"], ["unlink"], ["git", "clean"], ["git", "rm"],
                                                ["git", "push"], ["fakeask"])}, prompts)
        report = self.report(result)
        # fake_dup is the fifth table (index 4) after the four built-in ones.
        for cid, index, expected in (("delete_non_temp", 0, 4), ("git_push", 1, 1), ("fake_dup", 4, 1)):
            self.assertEqual(expected, self.category_count(report, cid, index), f"{cid}\n{report}")

    # --- dot paths ---------------------------------------------------------------

    def test_cli_config_with_a_dot_slash_prefix_is_read(self):
        self.real_cli = True
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedot"]]}),
                                                         encoding="utf-8")
        result = self.run_tool(self.GEN, "--config", "./agent-permission.toml")
        self.assertEqual(0, result.rc, result)
        self.assertIn(self.key(["fakedot"]), self.decisions(result, "deny"))

    def test_dot_workspace_resolves_to_the_config_directory(self):
        result = self.ok(workspaces=["."], deny={"paths": ["docs/**"]})
        self.assert_relative_output(result, [str(self.aux)])
        self.assertNotIn(str(self.work), section(result.out, self.NATIVE), "cwd is never the basis")
        self.assertTrue(any("workspaces[0]" in l and "relative" in l for l in self.report(result).splitlines()))

    # --- installer preview -------------------------------------------------------

    def test_installer_preview_carries_warnings_and_resolved_roots_without_writes(self):
        self.cfg(workspaces=["/", "rel-root"], allow={"command_prefixes": [["python"]]}, deny={"paths": ["docs/**"]})
        before = tree(self.tmp)
        result = self.run_tool(self.INST, "--config", self.aux / "agent-permission.toml", "--target-dir", self.target)
        self.assertEqual(0, result.rc, result)
        self.assertIn("PREVIEW", result.out)
        report = self.report(result)
        self.assertEqual(1, len(root_warnings(report)), report)
        self.assertEqual(1, sum(l.startswith(R2_HEAD) for l in report.splitlines()), report)
        self.assertNotIn(R2, result.err)
        self.assertNotIn(str(self.work), section(result.out, self.NATIVE))
        self.assert_relative_output(result, [str(self.aux / "rel-root")], extra_root="/")
        self.assertEqual(before, tree(self.tmp), "preview writes nothing")


class CodexAutonomyTest(Shared, CT.Base):
    GEN, INST, NATIVE = CT.GENERATE, CT.INSTALL, "TOML SNIPPET"
    DECISION = {"allow": "allow", "prompt": "prompt", "deny": "forbidden"}

    def key(self, argv):
        return tuple(argv)

    def decisions(self, result, kind):
        return {a for a, d in rules_in(section(result.out, "RULES")).items() if d == self.DECISION[kind]}

    def profile(self, result):
        return tomllib.loads(section(result.out, "TOML SNIPPET"))["permissions"]["agent_permission_kit"]

    def assert_root_output(self, result, root):
        self.assertEqual({root: True}, self.profile(result)["workspace_roots"])

    def assert_relative_output(self, result, roots, extra_root=None):
        expected = {r: True for r in roots} | ({extra_root: True} if extra_root else {})
        self.assertEqual(expected, self.profile(result)["workspace_roots"])

    def category_count(self, report, cid, index):
        found = re.search(rf"^category {re.escape(cid)}: (\d+) command prefix rule", report, re.M)
        return int(found.group(1)) if found else 0

    def test_narrower_allow_overlap_is_reported(self):
        report = self.report(self.ok(allow={"command_prefixes": [["rm", "-i"]]}))
        self.assertTrue(any("overlap" in l.lower() and "always_allow.command_prefixes[0]" in l for l in report.splitlines()),
                        report)

    def test_always_allow_domains_join_the_profile_and_deny_wins(self):
        profile = self.profile(self.ok(allow={"domains": ["only.example.com"]}))
        self.assertEqual({"enabled": True, "domains": {"only.example.com": "allow"}}, profile["network"])
        both = self.ok(domains=["listed.example.com"], allow={"domains": ["Extra.example.com", "both.example.com"]},
                       deny={"domains": ["both.example.com"]})
        self.assertEqual({"listed.example.com": "allow", "extra.example.com": "allow", "both.example.com": "deny"},
                         self.profile(both)["network"]["domains"])
        self.assertNotIn("would widen", self.report(both))
        self.assertNotIn("every allowed host is also denied", self.report(both))

    def test_fully_denied_allowlist_disables_network_without_proxy(self):
        for mode, flags, listed, extra in (
            ("normal", (), [], ["extra.example.com"]),
            ("normal", ("--autonomy",), ["listed.example.com"], []),
            ("full", ("--autonomy", "--verbose"), ["Listed.example.com"], ["extra.example.com"]),
        ):
            with self.subTest(mode=mode, flags=flags):
                result = self.gen(*flags, mode=mode, domains=listed, allow={"domains": extra},
                                  deny={"domains": ["listed.example.com", "extra.example.com"]})
                snippet = section(result.out, self.NATIVE)
                self.assertEqual({"enabled": False}, self.profile(result)["network"])
                self.assertNotIn("[features]", snippet)
                self.assertNotIn("network_proxy", snippet)
                report = self.report(result)
                self.assertRegex(report, r"WARNING: every allowed host is also denied.*network\.enabled = false")
                self.assertNotIn("features.network_proxy", report)
                if listed:
                    self.assertIn("network.allowed_domains[0]: also denied; deny wins", report)
                if extra:
                    self.assertIn("always_allow.domains[0]: also denied; deny wins", report)


class ClaudeAutonomyTest(Shared, CC.Base):
    GEN, INST, NATIVE = CC.GENERATE, CC.INSTALL, "JSON SNIPPET"
    DECISION = {"allow": "allow", "prompt": "ask", "deny": "deny"}

    def key(self, argv):
        return f"Bash({' '.join(argv)} *)"

    def decisions(self, result, kind):
        return set(permissions(result.out)[self.DECISION[kind]])

    def assert_root_output(self, result, root):
        anchored = {"/": "//src/**", "~/": "~/src/**"}[root]
        self.assertEqual([f"Edit({anchored})", f"Read({anchored})"], permissions(result.out)["deny"])
        self.assert_baseline_shape(result)

    def assert_relative_output(self, result, roots, extra_root=None):
        expected = [f"/{r}/docs/**" for r in roots] + (["//docs/**"] if extra_root == "/" else [])
        self.assertEqual(sorted(f"{tool}({p})" for tool in ("Read", "Edit") for p in expected),
                         permissions(result.out)["deny"])
        self.assert_baseline_shape(result)

    def category_count(self, report, cid, index):
        label = cid if cid in CT.G.BUILTIN else f"custom entry {index}"
        found = re.search(rf"^category {re.escape(label)}: (\d+) ask entr", report, re.M)
        return int(found.group(1)) if found else 0

    def test_drive_root_is_anchored_in_posix_form(self):
        # Claude Code matches Windows paths in POSIX form: C:\\x becomes /c/x, written //c/x (official docs).
        for drive in ("C:\\", "C:/"):
            with self.subTest(drive=drive):
                result = self.ok(workspaces=["/", drive], deny={"paths": ["docs/**"]})
                self.assertEqual(["Edit(//c/docs/**)", "Edit(//docs/**)", "Read(//c/docs/**)", "Read(//docs/**)"],
                                 permissions(result.out)["deny"])
                report = self.report(result)
                self.assertNotRegex(report, r"workspaces\[1\]: root form cannot be anchored")
                self.assertTrue(any("workspaces[1]" in l and "drive root" in l and "anchored to it" in l
                                    for l in root_warnings(report)), report)

    def assert_baseline_shape(self, result):
        snippet = section(result.out, "JSON SNIPPET")
        self.assertEqual({"permissions"}, set(json.loads(snippet)))
        self.assertEqual(set(CC.LISTS), set(json.loads(snippet)["permissions"]))
        self.assertNotIn("additionalDirectories", snippet, "roots never become additional directories")

    def test_network_allowed_domains_never_become_webfetch_or_sandbox_entries(self):
        result = self.ok(domains=["net.example.com"])
        perms = permissions(result.out)
        self.assertEqual([], [e for key in CC.LISTS for e in perms[key] if "net.example.com" in e])
        self.assertEqual([], [e for key in CC.LISTS for e in perms[key] if e.startswith("WebFetch")])
        self.assert_baseline_shape(result)
        self.assertNotIn("allowedDomains", result.out)
        self.assertRegex(self.report(result), r"network\.allowed_domains\[0\]")


if __name__ == "__main__":
    unittest.main()
