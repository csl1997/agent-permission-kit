#!/usr/bin/env python3
"""Tests for tools/generate_codex.py and tools/install_codex.py.

Usage: python3 -m unittest discover -s tests -p "*_test.py"
Standard library only (Python 3.11 or newer). CLI cases use main() and subprocesses
with a scratch HOME, CODEX_HOME, working directory and bytecode prefix inside
one physically resolved temporary directory; nothing else is read or written.
All commands, hosts and paths are fakes. The optional `codex execpolicy check`
test only evaluates argv lists and is skipped, as unverified, without codex.
"""

import sys

if sys.version_info < (3, 11):
    sys.exit("generate_codex_test.py requires Python 3.11 or newer (tomllib)")
sys.dont_write_bytecode = True

import ast
import contextlib
import datetime as dt
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .cli_runner import cli_text, isolated_env, run_cli, symlink
else:
    from cli_runner import cli_text, isolated_env, run_cli, symlink

ROOT = Path(__file__).resolve().parent.parent
GENERATE = ROOT / "tools" / "generate_codex.py"
INSTALL = ROOT / "tools" / "install_codex.py"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import _common as common
import generate_codex as G  # noqa: E402
import install_codex as I  # noqa: E402

RULES_NAME = "agent_permission_kit.rules"
CONFIG_NAME = "agent-permission-kit.config.toml"
DEST_ROOT = "C:/fake/dest" if os.name == "nt" else "/fake/dest"
FUTURE = "2999-12-31T23:59:59Z"
AT = chr(64)
OPT_OUT_TAIL = "[autonomy]\nprotect_control_plane = false\n"


def toml_value(value):
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(v)}" for k, v in value.items()) + " }"
    return json.dumps(value)


def config(mode="normal", workspaces=("~/project",), domains=(), allow=None, deny=None, cats=None, tail="", network_mode=None):
    def table(name, given):
        given = given or {}
        return f"[{name}]\n" + "".join(
            f"{k} = {toml_value(list(given.get(k, [])))}\n"
            for k in ("command_prefixes", "paths", "domains", "tools", "categories")
        )

    cats = {c: {} for c in G.BUILTIN} | (cats or {})
    text = f"mode = {toml_value(mode)}\nworkspaces = {toml_value(list(workspaces))}\n"
    network_mode = network_mode or ("allowlist" if domains or (allow or {}).get("domains") else "unrestricted")
    text += f'[network]\nmode = "{network_mode}"\nallowed_domains = {toml_value(list(domains))}\n'
    text += table("always_allow", allow) + table("always_deny", deny)
    for cid, matchers in cats.items():
        text += f'[dangerous_categories.{cid}]\ndescription = "Fake."\nmatchers = {toml_value(matchers)}\n'
    return text + "[learning]\nenabled = false\n[notify]\non_timeout = true\n" + tail


def learned(name, expires=FUTURE, extra=""):
    return f'[[learned_rules]]\nargv = ["{name}"]\n{extra}expires = {expires}\n'


def section(out, title):
    found = re.search(rf"^----- BEGIN {title} -----\n(.*?)^----- END {title} -----$", out, re.S | re.M)
    return found.group(1) if found else None


def rules_in(text):
    found = {}
    for line in text.splitlines():
        if line.startswith("prefix_rule("):
            call = ast.parse(line, mode="eval").body
            kw = {k.arg: ast.literal_eval(k.value) for k in call.keywords}
            found[tuple(kw["pattern"])] = kw["decision"]
    return found


def tree(root):
    """Relative path -> bytes (files), link target (symlinks), None (directories) or a
    ("special", type) marker (fifos, sockets, devices); nothing is followed or opened
    except regular files."""
    found = {}
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            path = os.path.join(base, name)
            rel = Path(path).relative_to(root).as_posix()
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                found[rel] = os.readlink(path)
            elif stat.S_ISDIR(mode):
                found[rel] = None
            elif stat.S_ISREG(mode):
                found[rel] = Path(path).read_bytes()
            else:
                found[rel] = ("special", stat.S_IFMT(mode))
    return found


class Result:
    def __init__(self, proc):
        self.rc, self.out, self.err = proc.returncode, cli_text(proc.stdout), cli_text(proc.stderr)

    def __repr__(self):
        return f"rc={self.rc}\n--stdout--\n{self.out}\n--stderr--\n{self.err}"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="apk-codex-")))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.home, self.work, self.aux, self.pyc = (self.tmp / n for n in ("home", "work", "inputs", "pyc"))
        self.target = self.tmp / "rules_dir"
        for d in (self.home / ".codex" / "rules", self.work, self.aux, self.pyc, self.target):
            d.mkdir(parents=True)
        (self.home / ".codex" / "config.toml").write_text('model = "fake"\n', encoding="utf-8", newline="\n")
        (self.target / "other.rules").write_text('prefix_rule(pattern = ["fakekeep"], decision = "prompt")\n', encoding="utf-8", newline="\n")
        self.env = isolated_env({
            "PATH": os.environ.get("PATH", ""), "HOME": str(self.home),
            "CODEX_HOME": str(self.tmp / "elsewhere"), "PYTHONPYCACHEPREFIX": str(self.pyc),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
        })
        self.before_pycache = set(ROOT.joinpath("tools").rglob("__pycache__"))

    def tearDown(self):
        self.assertEqual(self.before_pycache, set(ROOT.joinpath("tools").rglob("__pycache__")))
        self.assertEqual([], list(self.pyc.rglob("*")), "bytecode must not be written")

    def cfg(self, text=None, **kw):
        path = self.aux / "agent-permission.toml"
        path.write_text(config(**kw) if text is None else text, encoding="utf-8", newline="\n")
        return path

    def run_tool(self, script, *args, cwd=None):
        proc = run_cli(script, *args, cwd=cwd or self.work, env=self.env,
                       real=getattr(self, "real_cli", False))
        return Result(proc)

    def gen(self, *flags, **kw):
        result = self.run_tool(GENERATE, "--config", self.cfg(**kw), *flags)
        self.assertEqual(0, result.rc, result)
        return result

    def rules(self, **kw):
        return rules_in(section(self.gen(**kw).out, "RULES"))

    def install(self, *args, **kw):
        return self.run_tool(INSTALL, "--config", self.aux / "agent-permission.toml", *args, **kw)

    def assert_clean_failure(self, result, secret=None):
        self.assertNotEqual(0, result.rc, result)
        self.assertNotIn("Traceback", result.err, result)
        self.assertNotIn("BEGIN", result.out, "nothing may be printed on failure")
        if secret:
            self.assertNotIn(secret, result.out + result.err)


class NetworkPolicyTest(unittest.TestCase):
    def parse(self, **fields):
        return common.parse({"mode": "normal", "workspaces": ["."], **fields}, str(ROOT))

    def test_defaults_and_domain_sources(self):
        allow = {"domains": ["Example.org"]}
        for fields in ({}, {"always_allow": {"domains": []}}, {"always_deny": allow}):
            self.assertEqual("unrestricted", self.parse(**fields).network_mode)
        for fields in ({}, {"network": {"mode": "allowlist"}}):
            cfg = self.parse(always_allow=allow, **fields)
            self.assertEqual("allowlist", cfg.network_mode)
            self.assertEqual(["example.org"], cfg.allow["domains"])
        cfg = self.parse(network={"mode": "unrestricted"}, always_allow=allow)
        self.assertEqual("unrestricted", cfg.network_mode)

    def test_invalid_network_diagnostics(self):
        for network in ({}, {"allowed_domains": []}, {"allowed_domains": ["example.org"]},
                        {"mode": "private_marker"}, {"mode": False}, {"mode": []}):
            with self.subTest(network=network), self.assertRaises(common.Failure) as caught:
                self.parse(network=network)
            for name in common.NETWORK_MODES:
                self.assertIn(name, str(caught.exception))
            self.assertNotIn("private_marker", str(caught.exception))
        for network, extra, hint in (
            ({"mode": "allowlist"}, {}, "offline.*unrestricted"),
            ({"mode": "offline", "allowed_domains": ["example.org"]}, {}, "offline"),
            ({"mode": "offline"}, {"always_allow": {"domains": ["example.org"]}}, "always_allow.domains"),
            ({"mode": "unrestricted", "allowed_domains": ["example.org"]}, {}, "allowlist"),
            ({"mode": "offline", "unknown": True}, {}, "unknown field"),
            ({"mode": "allowlist", "allowed_domains": ["*.example.org"]}, {}, "valid host"),
        ):
            with self.subTest(network=network), self.assertRaisesRegex(common.Failure, hint):
                self.parse(network=network, **extra)


class GeneratorTest(Base):
    def test_three_blocks_and_determinism(self):
        first = self.gen()
        for title in ("RULES", "TOML SNIPPET", "COVERAGE REPORT"):
            self.assertIsNotNone(section(first.out, title), title)
        self.assertEqual(first.out, self.gen().out)

    def test_decisions_by_mode(self):
        for mode in ("strict", "normal"):
            rules = self.rules(mode=mode)
            for argv in (("git", "push"), ("rm",), ("rmdir",), ("unlink",), ("git", "clean"), ("git", "rm")):
                self.assertEqual("prompt", rules[argv], (mode, argv))
        self.assertEqual({}, self.rules(mode="full"))

    def test_lists_categories_and_conflicts(self):
        cats = {"payment": {"command_prefixes": [["fakepay"]]}, "fake_deploy": {"command_prefixes": [["fakedeploy", "--prod"]]}}
        allow = {"command_prefixes": [["fakecli"], ["fakeboth"], ["git", "push"]]}
        deny = {"command_prefixes": [["fakecli", "wipe"], ["fakeboth"], ["fakeboth"]]}
        result = self.gen(allow=allow, deny=deny, cats=cats)
        rules = rules_in(section(result.out, "RULES"))
        self.assertEqual("allow", rules[("fakecli",)])
        self.assertEqual("forbidden", rules[("fakecli", "wipe")])
        self.assertEqual("forbidden", rules[("fakeboth",)])
        self.assertEqual("allow", rules[("git", "push")], "an owner allow covering the built-in prompt wins")
        self.assertEqual("prompt", rules[("fakepay",)])
        self.assertEqual("prompt", rules[("fakedeploy", "--prod")])
        self.assertEqual(1, section(result.out, "RULES").count('"fakeboth"'))
        self.assertIn("conflict:", section(result.out, "COVERAGE REPORT"))
        full = self.rules(mode="full", allow=allow, deny=deny, cats=cats)
        self.assertEqual({("fakecli",): "allow", ("fakecli", "wipe"): "forbidden", ("fakeboth",): "forbidden", ("git", "push"): "allow"}, full)

    def test_literals_round_trip_and_control_characters(self):
        argv = ["fakeecho", 'quo"te\'s', "naïve ☃", "back\\slash", "tab\there", "line1\nline2", "cr\rx"]
        rules = self.rules(deny={"command_prefixes": [argv]})
        self.assertEqual("forbidden", rules[tuple(argv)])
        for bad in ("\x01", "\x7f", "\x85"):
            result = self.run_tool(GENERATE, "--config", self.cfg(deny={"command_prefixes": [["fakeecho", "a" + bad]]}))
            self.assert_clean_failure(result)
            self.assertIn("control character", result.err)

    def test_snippet_profile_network_and_workspaces(self):
        result = self.gen(workspaces=["~/fake-ws", "/fake/abs ws", "rel-root"], domains=["Allowed.Example.com", "both.example.com"],
                          allow={"domains": ["both.example.com", "unlisted.example.com"]},
                          deny={"domains": ["both.example.com", "blocked.example.com"]})
        data = tomllib.loads(section(result.out, "TOML SNIPPET"))
        profile = data["permissions"]["agent_permission_kit"]
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual({"network_proxy": True}, data["features"])
        self.assertEqual(":workspace", profile["extends"])
        self.assertEqual({"~/fake-ws": True, "/fake/abs ws": True, str(self.aux / "rel-root"): True}, profile["workspace_roots"])
        self.assertTrue(profile["network"]["enabled"])
        self.assertEqual({"allowed.example.com": "allow", "both.example.com": "deny", "blocked.example.com": "deny",
                          "unlisted.example.com": "allow"}, profile["network"]["domains"])
        report = section(result.out, "COVERAGE REPORT")
        self.assertRegex(report, r"workspaces\[2\].*relative.*config")
        self.assertRegex(report, r"always_allow\.domains\[0\].*deny wins")

    def test_unrestricted_deny_only_does_not_enable_proxy(self):
        for deny in (None, {"domains": ["blocked.example.com"]}):
            result = self.gen(deny=deny)
            data = tomllib.loads(section(result.out, "TOML SNIPPET"))
            self.assertNotIn("features", data)
            self.assertEqual({"enabled": True}, data["permissions"][G.PROFILE]["network"])
            if deny:
                self.assertIn("always_deny.domains[0]: not enforced", result.out)

    def test_report_gaps_warnings_and_categories(self):
        cats = {"fake_site": {"paths": ["site/**"], "tools": ["FakeTool"], "domains": ["site.example.com"]}}
        result = self.gen("--verbose", allow={"command_prefixes": [["fakecli"]], "tools": ["FakeAllow"]},
                          deny={"paths": ["fake_dist/**"], "categories": ["payment"]}, cats=cats)
        report = section(result.out, "COVERAGE REPORT")
        for line in ('always_allow.tools[0] = "FakeAllow"', 'always_deny.paths[0] = "fake_dist/**"',
                     'always_deny.categories[0] = "payment": semantic category, not a command prefix',
                     'dangerous_categories.fake_site.matchers.paths[0] = "site/**"',
                     'dangerous_categories.fake_site.matchers.tools[0] = "FakeTool"',
                     'dangerous_categories.fake_site.matchers.domains[0] = "site.example.com"'):
            self.assertIn(line, report)
        for cid in ("external_message", "payment"):
            self.assertRegex(report, rf"category {cid}: no command prefix: advisory only, not enforced")
        for topic in ("approval_timeout_seconds", "learning", "temp_file_patterns", "no default-deny", "MCP", "unverified"):
            self.assertIn(topic, report)
        self.assertIn("OUTSIDE the sandbox without a prompt", report)
        self.assertIn("OUTSIDE the sandbox without a prompt", result.err)

    def test_ttl_boundary_is_exact(self):
        exp = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
        entry = {"argv": ["fakelearn"], "expires": exp}
        self.assertEqual("expired", G.learned_status(entry, exp))
        self.assertEqual("active", G.learned_status(entry, exp - dt.timedelta(microseconds=1)))
        shifted = {"argv": ["fakelearn"], "match": "prefix", "expires": exp.astimezone(dt.timezone(dt.timedelta(hours=5)))}
        self.assertEqual("expired", G.learned_status(shifted, exp))
        for bad in ({}, {"argv": ["x"]}, {"argv": [], "expires": exp}, {"argv": ["x"], "expires": exp, "match": "glob"},
                    {"argv": ["x"], "expires": exp.replace(tzinfo=None)}, {"argv": ["x"], "expires": FUTURE}, "text"):
            self.assertEqual("invalid", G.learned_status(bad, exp), bad)

    def test_learned_rules_are_reported_not_emitted_or_printed(self):
        tail = (learned("fakelearn-future") + learned("fakelearn-past", "2001-01-01T00:00:00Z", 'match = "prefix"\n')
                + learned("fakelearn-naive", "2999-12-31T23:59:59") + learned("fakelearn-quoted", f'"{FUTURE}"')
                + '[[learned_rules]]\nargv = ["fakelearn-missing"]\n')
        result = self.gen(tail=tail)
        self.assertNotIn("fakelearn", result.out + result.err)
        lines = [l for l in section(result.out, "COVERAGE REPORT").splitlines() if l.startswith("learned_rules[")]
        self.assertEqual(5, len(lines))
        for index, word in enumerate(("report-only", "expired", "invalid", "invalid", "invalid")):
            self.assertIn(word, lines[index])

    def test_malformed_and_invalid_configs_fail_cleanly(self):
        good = config()
        bad_cat = good.replace("[dangerous_categories.payment]\n", "[dangerous_categories.payment]\nsecret_marker = 1\n")
        cases = {
            "syntax": 'mode = "normal\nsecret_marker_value = 1\n', "duplicate": "secret_marker_key = 1\nsecret_marker_key = 2\n" + good,
            "empty": "", "mode": config(mode="yolo"), "mode type": good.replace('"normal"', "3", 1), "builtin unknown field": bad_cat,
            "empty argv": config(deny={"command_prefixes": [[]]}), "flat prefix": config(deny={"command_prefixes": ["secret_marker"]}),
            "argv type": config(deny={"command_prefixes": [["fakecli", 1]]}), "unknown field": good.replace("[always_deny]\n", "[always_deny]\nsecret_marker = []\n"),
            "custom no matcher": config(cats={"fake_custom": {}}), "workspace dots": config(workspaces=["/fake/../x"]),
            "workspace relative dots": config(workspaces=["secret_marker/../x"]), "wildcard host": config(domains=["*.example.com"]),
            "host url": config(domains=["https://sub.example.com/x"]), "single label": config(allow={"domains": ["localhost"]}),
            "not utf8": None,
        }
        for label, text in cases.items():
            with self.subTest(label):
                path = self.cfg(text or "")
                if text is None:
                    path.write_bytes(b"\xff\xfe\x00")
                result = self.run_tool(GENERATE, "--config", path)
                self.assert_clean_failure(result, secret="secret_marker")
        self.assert_clean_failure(self.run_tool(GENERATE, "--config", self.aux / "absent.toml"))
        self.assert_clean_failure(self.run_tool(GENERATE))

    def test_config_defaults_to_work_directory_file(self):
        self.real_cli = True
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8", newline="\n")
        result = self.run_tool(GENERATE)
        self.assertEqual(0, result.rc, result)
        self.assertEqual("forbidden", rules_in(section(result.out, "RULES"))[("fakedefault",)])


class InstallerTest(Base):
    def apply(self, target=None, **kw):
        self.cfg(**kw)
        return self.install("--target-dir", target or self.target, "--apply")

    def test_preview_is_default_and_writes_nothing(self):
        self.cfg(deny={"command_prefixes": [["fakecli", "wipe"]]})
        missing = self.tmp / "not" / "yet" / "rules"
        before = tree(self.tmp)
        for target in (self.target, missing):
            result = self.install("--target-dir", target)
            self.assertEqual(0, result.rc, result)
            self.assertIn("PREVIEW", result.out)
            self.assertIn(str(Path(target) / RULES_NAME), result.out)
            self.assertIn('+prefix_rule(pattern = ["fakecli", "wipe"], decision = "forbidden")', result.out)
            for title in ("DIFF", "TOML SNIPPET", "COVERAGE REPORT"):
                self.assertIsNotNone(section(result.out, title))
        self.assertEqual(before, tree(self.tmp))

    def test_preview_diff_against_existing_file(self):
        (self.target / RULES_NAME).write_text("# old fake line\n", encoding="utf-8", newline="\n")
        self.cfg()
        before = tree(self.tmp)
        lines = self.install("--target-dir", self.target).out.splitlines()
        self.assertIn("-# old fake line", lines)
        self.assertTrue(any(l.startswith("+++ ") for l in lines))
        self.assertEqual(before, tree(self.tmp))

    def test_apply_new_file_with_verified_readback(self):
        generated = section(self.gen().out, "RULES")
        before = tree(self.tmp)
        result = self.apply()
        self.assertEqual(0, result.rc, result)
        self.assertIn("verified: byte-for-byte readback matches", result.out)
        after = tree(self.tmp)
        self.assertEqual({f"rules_dir/{RULES_NAME}"}, set(after) - set(before))
        self.assertEqual(generated.encode(), after[f"rules_dir/{RULES_NAME}"])
        self.assertEqual({k: v for k, v in before.items()}, {k: after[k] for k in before})

    def test_apply_creates_missing_directories_and_leaves_others(self):
        result = self.apply(self.tmp / "new" / "deeper")
        self.assertEqual(0, result.rc, result)
        self.assertTrue((self.tmp / "new" / "deeper" / RULES_NAME).is_file())
        self.assertEqual('model = "fake"\n', (self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))

    def test_overwrite_makes_exclusive_bak_and_unchanged_is_noop(self):
        (self.target / RULES_NAME).write_text("# previous fake\n", encoding="utf-8", newline="\n")
        self.assertEqual(0, self.apply(deny={"command_prefixes": [["fakecli", "one"]]}).rc)
        backups = [n for n in os.listdir(self.target) if n.endswith(".bak")]
        self.assertEqual(1, len(backups), backups)
        self.assertTrue(backups[0].startswith(RULES_NAME + "."))
        self.assertRegex(backups[0], r"\.\d{8}T\d{12}Z(-\d+)?\.bak$")
        self.assertEqual("# previous fake\n", (self.target / backups[0]).read_text(encoding="utf-8"))
        self.assertEqual({"other.rules", RULES_NAME}, {n for n in os.listdir(self.target) if n.endswith(".rules")})
        before = tree(self.tmp)
        again = self.install("--target-dir", self.target, "--apply")
        self.assertEqual(0, again.rc, again)
        self.assertIn("no-op", again.out)
        self.assertEqual(before, tree(self.tmp), "an unchanged file needs no backup and no write")
        self.assertEqual(0, self.apply(deny={"command_prefixes": [["fakecli", "two"]]}).rc)
        self.assertEqual(2, len([n for n in os.listdir(self.target) if n.endswith(".bak")]))

    def test_readback_mismatch_fails_and_never_claims_success(self):
        self.cfg()
        for existing in (None, "# keep me\n"):
            if existing:
                (self.target / RULES_NAME).write_text(existing, encoding="utf-8", newline="\n")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(I, "readback", return_value=b"tampered"):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = I.main(["--config", str(self.aux / "agent-permission.toml"), "--target-dir", str(self.target), "--apply"])
            self.assertEqual(1, rc)
            self.assertNotIn("verified", out.getvalue())
            self.assertRegex(err.getvalue(), r"FAILED|failed")
        self.assertEqual("# keep me\n", (self.target / RULES_NAME).read_text(encoding="utf-8"), "a failed backup must leave the target alone")

    def test_config_defaults_to_work_directory_file(self):
        self.real_cli = True
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            self.assert_clean_failure(self.run_tool(INSTALL, "--target-dir", self.target, *flags))
        self.assertEqual(before, tree(self.tmp), "an absent default config must write nothing")
        (self.work / "agent-permission.toml").write_text(config(deny={"command_prefixes": [["fakedefault"]]}), encoding="utf-8", newline="\n")
        preview = self.run_tool(INSTALL, "--target-dir", self.target)
        self.assertEqual(0, preview.rc, preview)
        self.assertIn('+prefix_rule(pattern = ["fakedefault"], decision = "forbidden")', preview.out)
        applied = self.run_tool(INSTALL, "--target-dir", self.target, "--apply")
        self.assertEqual(0, applied.rc, applied)
        self.assertIn("fakedefault", (self.target / RULES_NAME).read_text(encoding="utf-8"))

    def test_invalid_config_apply_writes_nothing(self):
        self.cfg('mode = "yolo"\n')
        before = tree(self.tmp)
        self.assert_clean_failure(self.install("--target-dir", self.target, "--apply"))
        self.assertEqual(before, tree(self.tmp))

    def test_unsafe_targets_are_refused_without_disclosure(self):
        self.cfg()
        real = self.tmp / "real_parent"
        (real / "rules").mkdir(parents=True)
        victim = self.aux / "victim.txt"
        victim.write_text("do not touch\n", encoding="utf-8", newline="\n")
        secret = self.aux / "secret_marker.txt"
        secret.write_text("secret_marker_content\n", encoding="utf-8", newline="\n")
        hard = self.tmp / "hard"
        hard.mkdir()
        os.link(secret, hard / RULES_NAME)
        cases = [hard, victim, self.tmp / "a" / ".." / "rules_dir"]
        fifo = self.tmp / "fifo"
        if os.name == "posix":
            fifo.mkdir()
            os.mkfifo(fifo / RULES_NAME)
            cases.append(fifo)
        with self.subTest(kind="symlink"):
            symlink(self.tmp / "link_parent", real, target_is_directory=True)
            symlink(self.tmp / "link_dir", real, target_is_directory=True)
            symlink(self.target / RULES_NAME, victim)
            cases.extend([self.tmp / "link_dir", self.tmp / "link_parent" / "rules", self.target])
        for target in cases:
            self.real_cli = target == fifo  # keep a process timeout for a blocking open
            for flags in ((), ("--apply",)):
                with self.subTest(target=target.name, flags=flags):
                    before = tree(self.tmp)
                    result = self.install("--target-dir", target, *flags)
                    self.assert_clean_failure(result, secret="secret_marker_content")
                    self.assertEqual(before, tree(self.tmp))
        self.assertEqual("do not touch\n", victim.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "posix", "POSIX directory permissions required")
    def test_readonly_directory_apply_fails_without_changes_or_success(self):
        self.cfg()
        (self.target / RULES_NAME).write_text("# keep me\n", encoding="utf-8", newline="\n")
        original_mode = stat.S_IMODE(self.target.stat().st_mode)
        try:
            os.chmod(self.target, 0o500)
            probe = self.target / "write_probe"
            try:
                probe.write_text("x", encoding="utf-8", newline="\n")
            except OSError:
                pass
            else:
                probe.unlink()
                self.skipTest("directory writes not prohibited here (running as root?); readonly failure unverified")
            before = tree(self.tmp)
            result = self.install("--target-dir", self.target, "--apply")
            self.assertNotEqual(0, result.rc, result)
            self.assertNotIn("Traceback", result.err, result)
            self.assertNotIn("verified", result.out, result)
            self.assertEqual(before, tree(self.tmp), "a failed apply must change nothing")
        finally:
            os.chmod(self.target, original_mode)
        self.assertEqual("# keep me\n", (self.target / RULES_NAME).read_text(encoding="utf-8"))
        self.assertEqual([], [n for n in os.listdir(self.target) if n.endswith(".bak")])

    def test_user_scope_ignores_codex_home(self):
        self.cfg()
        result = self.install("--scope", "user")
        self.assertEqual(0, result.rc, result)
        self.assertIn(str(self.home / ".codex" / "rules" / RULES_NAME), result.out)
        self.assertNotIn("elsewhere", result.out)
        self.assertEqual(0, self.install("--scope", "user", "--apply").rc)
        self.assertTrue((self.home / ".codex" / "rules" / RULES_NAME).is_file())
        self.assertFalse((self.tmp / "elsewhere").exists())
        self.assertEqual('model = "fake"\n', (self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))

    def test_project_scope_uses_git_toplevel_and_worktrees(self):
        if shutil.which("git", path=self.env["PATH"]) is None:
            self.skipTest("git not available; project scope unverified")
        repo = self.tmp / "repo"
        (repo / "sub").mkdir(parents=True)
        identity = ["-c", "user.name=Fake", "-c", f"user.email=fake{AT}example.com"]
        for args in (["init", "-q"], [*identity, "commit", "-q", "--allow-empty", "-m", "i"],
                     ["worktree", "add", "-q", str(self.tmp / "wt"), "-b", "fake-branch"]):
            subprocess.run(["git", *args], cwd=repo, env=self.env, check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        self.cfg()
        before = tree(self.tmp)
        result = self.install(cwd=repo / "sub")
        self.assertEqual(0, result.rc, result)
        self.assertIn(str(repo / ".codex" / "rules" / RULES_NAME), result.out)
        self.assertEqual(before, tree(self.tmp), "preview must not create .codex")
        self.assertEqual(0, self.install("--apply", cwd=self.tmp / "wt").rc)
        self.assertTrue((self.tmp / "wt" / ".codex" / "rules" / RULES_NAME).is_file())
        self.assertFalse((repo / ".codex").exists())
        explicit = self.install("--scope", "project", cwd=repo / "sub")
        self.assertEqual(result.out, explicit.out)

    def test_project_scope_outside_repository_fails(self):
        self.cfg()
        before = tree(self.tmp)
        for flags in ((), ("--apply",)):
            self.assert_clean_failure(self.install(*flags))
        self.assertEqual(before, tree(self.tmp))


class PortablePathsTest(unittest.TestCase):
    def test_local_drives_and_ambiguous_windows_paths(self):
        for path in (r"C:\demo", "D:/demo/sub dir", "E:/"):
            self.assertTrue(common.windows_path(path))
        self.assertFalse(common.windows_path(r"folder\nested"))
        for path in (r"C:relative", "D:", r"\root", "/root", r"\\server\share\dir",
                     r"\\?\C:\folder", r"D:\file:stream", r".claude.\file", "file "):
            with self.subTest(path=path), self.assertRaises(common.Failure):
                common.windows_path(path)

    def test_native_profile_and_git_crlf(self):
        with mock.patch.dict(os.environ, {"HOME": "alternate", "USERPROFILE": "profile"}, clear=True):
            with mock.patch.object(os, "name", "nt"):
                self.assertEqual("profile", common.home_directory())
                del os.environ["USERPROFILE"]
                self.assertEqual("", common.home_directory())
            with mock.patch.object(os, "name", "posix"):
                self.assertEqual("alternate", common.home_directory())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "test repo 例"
            result = subprocess.CompletedProcess([], 0, (path.as_posix() + "\r\n").encode("utf-8"))
            with mock.patch.object(common.subprocess, "run", return_value=result):
                self.assertEqual(str(path), common.git_toplevel(tmp))

    def test_reparse_points_stop_both_directory_and_file_checks(self):
        info = mock.Mock(st_mode=stat.S_IFREG, st_file_attributes=0x400)
        with mock.patch.object(os, "lstat", return_value=info), mock.patch.object(os, "open") as opened:
            with self.assertRaisesRegex(common.Failure, "reparse"):
                common.inspect("settings")
            with self.assertRaisesRegex(common.Failure, "reparse"):
                common.check_chain("folder")
            opened.assert_not_called()


class PublicCheckCoverageTest(unittest.TestCase):
    """The public-file checker scans the adapter's tools, doc and test; nothing is weakened."""

    def test_new_files_are_scanned_and_planted_sensitive_sample_is_reported(self):
        import check_public_files as C

        added = ("docs/adapters_codex.md", "tools/generate_codex.py", "tools/install_codex.py", "tests/generate_codex_test.py")
        for rel in added:
            self.assertIn(rel, C.FILES)
        sample = "/U" + "sers/fakeperson/project\n"  # split fake sample, never matched in this source
        with tempfile.TemporaryDirectory() as raw:
            root = os.path.realpath(raw)
            for rel in added:
                path = os.path.join(root, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).write_text(sample, encoding="utf-8", newline="\n")
            errors, _ = C.run(root)
        for rel in added:
            self.assertIn(f"{rel}: macOS home path detected on line(s) 1", errors)


class CodexExecpolicyTest(Base):
    """Evaluates installed rules with `codex execpolicy check`; evaluation only."""

    def decision(self, rules_file, argv):
        proc = subprocess.run([self.codex, "execpolicy", "check", "--rules", str(rules_file), "--", *argv],
                              env=self.env, cwd=str(self.work), capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        return json.loads(proc.stdout).get("decision")

    def setUp(self):
        super().setUp()
        self.codex = shutil.which("codex", path=self.env["PATH"])
        if not self.codex:
            self.skipTest("codex binary not found; execpolicy integration UNVERIFIED")
        try:
            helped = subprocess.run([self.codex, "execpolicy", "--help"], env=self.env, cwd=str(self.work),
                                    capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
            has_check = helped.returncode == 0 and re.search(rb"\bcheck\b", helped.stdout + helped.stderr) is not None
        except (OSError, subprocess.TimeoutExpired):
            has_check = False
        if not has_check:
            self.skipTest("codex execpolicy check not available; integration UNVERIFIED")
        probe = self.aux / "probe.rules"
        probe.write_text('prefix_rule(pattern = ["fakeprobe"], decision = "forbidden")\n', encoding="utf-8", newline="\n")
        try:
            calibrated = self.decision(probe, ["fakeprobe", "x"]) == "forbidden"
        except (AssertionError, ValueError, OSError, subprocess.TimeoutExpired):
            calibrated = False
        if not calibrated:
            self.skipTest("codex execpolicy not understood; integration UNVERIFIED")

    def test_installed_rules_evaluate_as_designed(self):
        odd = ["fakeecho", 'quo"te\'s', "naïve ☃", "back\\slash"]
        result = self.apply_config(
            allow={"command_prefixes": [["fakecli"]]}, deny={"command_prefixes": [["fakecli", "wipe"], odd]},
            cats={"fake_deploy": {"command_prefixes": [["fakedeploy", "--prod"]]}})
        self.assertEqual(0, result.rc, result)
        rules_file = self.target / RULES_NAME
        for argv, expected in ((["fakecli", "status"], "allow"), (["fakecli", "wipe", "now"], "forbidden"),
                               (["fakedeploy", "--prod"], "prompt"), (["git", "push", "origin"], "prompt"),
                               ([*odd, "extra"], "forbidden"), (["fakedeploy", "--dry"], None)):
            with self.subTest(argv=argv):
                self.assertEqual(expected, self.decision(rules_file, argv))

    def apply_config(self, **kw):
        self.cfg(**kw)
        return self.run_tool(INSTALL, "--config", self.aux / "agent-permission.toml", "--target-dir", self.target, "--apply")


class AutonomyTest(unittest.TestCase):
    """--autonomy for the Codex generator, exercised through G.build (no files other than a temp config)."""

    def build(self, text, **kw):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "agent-permission.toml")
            Path(path).write_text(text, encoding="utf-8", newline="\n")
            return G.build(path, **kw)

    def snippet(self, text, **kw):
        return tomllib.loads(self.build(text, autonomy=True, **kw).snippet)

    def test_baseline_unchanged_without_autonomy(self):
        text = config(mode="normal") + 'presets = ["readonly_git"]\n'
        self.assertEqual(self.build(config()).snippet, self.build(config(), autonomy=False).snippet)
        self.assertNotIn("approval_policy", self.build(text).snippet)

    def test_strict_is_comment_only(self):
        snip = self.build(config(mode="strict"), autonomy=True).snippet
        self.assertEqual({}, tomllib.loads(snip))
        self.assertTrue(snip.strip().startswith("#"))

    def test_normal_policy_and_protection(self):
        data = self.snippet(config(mode="normal"), destinations=(f"{DEST_ROOT}/agent_permission_kit.rules",))
        self.assertEqual("on-request", data["approval_policy"])
        self.assertEqual("user", data["approvals_reviewer"])
        profile = data["permissions"]["agent_permission_kit"]
        self.assertEqual(":workspace", profile["extends"])
        fs = profile["filesystem"]
        for rel in ("agent-permission.toml", "AGENTS.md", "CLAUDE.md", ".claude/settings.json",
                    ".claude/settings.local.json", ".codex/rules", ".codex/config.toml"):
            self.assertEqual("read", fs[":workspace_roots"][rel], rel)
        self.assertEqual("read", fs[f"{DEST_ROOT}/agent_permission_kit.rules"])

    def test_glob_like_absolute_path_reported_not_emitted(self):
        result = self.build(config(mode="normal"), autonomy=True, destinations=(f"{DEST_ROOT}*/x.rules",))
        self.assertNotIn("dest*", result.snippet)
        self.assertIn("unrepresentable", result.report)

    def test_opt_out_reported_once(self):
        result = self.build(config(mode="normal", tail="[autonomy]\nprotect_control_plane = false\n"), autonomy=True)
        self.assertNotIn("filesystem", result.snippet)
        self.assertEqual(1, result.report.count("protect_control_plane = false"))

    def test_full_danger_without_network_keys(self):
        text = 'mode = "full"\nworkspaces = ["~/p"]\n' + OPT_OUT_TAIL
        data = self.snippet(text)
        self.assertEqual(":danger-full-access", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertEqual("user", data["approvals_reviewer"])
        self.assertNotIn("permissions", data)
        self.assertIn("cannot protect", self.build(text, autonomy=True).report)

    def test_full_without_network_keeps_native_control_plane_protection(self):
        text = 'mode = "full"\nworkspaces = ["/fake/apk-ws"]\n'
        data = self.snippet(text, destinations=(f"{DEST_ROOT}/agent_permission_kit.rules",))
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertEqual("user", data["approvals_reviewer"])
        profile = data["permissions"]["agent_permission_kit"]
        self.assertEqual(":workspace", profile["extends"])
        self.assertIn("/fake/apk-ws", profile["workspace_roots"])
        self.assertTrue(profile["workspace_roots"]["/fake/apk-ws"])
        fs = profile["filesystem"]
        for rel in ("agent-permission.toml", "AGENTS.md", "CLAUDE.md", ".claude/settings.json",
                    ".claude/settings.local.json", ".codex/rules", ".codex/config.toml"):
            self.assertEqual("read", fs[":workspace_roots"][rel], rel)
        self.assertEqual("read", fs[f"{DEST_ROOT}/agent_permission_kit.rules"])
        self.assertNotIn(":danger-full-access", self.build(text, autonomy=True).snippet)

    def test_template_mode_only_full_keeps_protection(self):
        template = (ROOT / "templates" / "agent-permission.example.toml").read_text(encoding="utf-8")
        self.assertEqual(1, template.count('\nmode = "normal"\n'))
        text = template.replace('\nmode = "normal"\n', '\nmode = "full"\n')
        self.assertEqual([], tomllib.loads(text)["network"]["allowed_domains"])
        result = self.build(text, autonomy=True)
        data = tomllib.loads(result.snippet)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertEqual("user", data["approvals_reviewer"])
        self.assertNotIn("network_proxy", data.get("features", {}))
        profile = data["permissions"]["agent_permission_kit"]
        self.assertTrue(profile["network"]["enabled"])
        self.assertNotIn("domains", profile["network"])
        for rel in ("agent-permission.toml", "AGENTS.md", ".codex/rules", ".codex/config.toml"):
            self.assertEqual("read", profile["filesystem"][":workspace_roots"][rel], rel)
        self.assertIn("control-plane protection keeps the workspace sandbox", result.report)
        lines = [l for l in result.report.splitlines() if l.startswith("network:")]
        self.assertEqual(1, len(lines), result.report)
        self.assertIn("unrestricted", lines[0])

    def test_protected_full_mode_only_enables_unproxied_network(self):
        text = 'mode = "full"\nworkspaces = ["/fake/apk-ws"]\n'
        result = self.build(text, autonomy=True, destinations=(f"{DEST_ROOT}/agent_permission_kit.rules",))
        data = tomllib.loads(result.snippet)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertNotIn("network_proxy", data.get("features", {}))
        profile = data["permissions"]["agent_permission_kit"]
        self.assertIs(True, profile["network"]["enabled"])
        self.assertNotIn("domains", profile["network"])
        fs = profile["filesystem"]
        for rel in G.CONTROL_PLANE:
            self.assertEqual("read", fs[":workspace_roots"][rel], rel)
        self.assertEqual("read", fs[f"{DEST_ROOT}/agent_permission_kit.rules"])
        lines = [l for l in result.report.splitlines() if l.startswith("network:")]
        self.assertEqual(1, len(lines), result.report)
        self.assertIn("network fields omitted", lines[0])
        self.assertIn("direct", lines[0])
        self.assertRegex(lines[0], r"(?i)conditional|\bif\b|\bwhen\b|\bunless\b")

    def test_protected_full_allow_domains_without_allowed_domains_uses_proxy_allowlist(self):
        text = 'mode = "full"\nworkspaces = ["/fake/apk-ws"]\n[always_allow]\ndomains = ["extra.example.com"]\n'
        result = self.build(text, autonomy=True)
        data = tomllib.loads(result.snippet)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertIs(True, data["features"]["network_proxy"])
        network = data["permissions"]["agent_permission_kit"]["network"]
        self.assertIs(True, network["enabled"])
        self.assertEqual({"extra.example.com": "allow"}, network["domains"])
        self.assertEqual("read", data["permissions"]["agent_permission_kit"]["filesystem"][":workspace_roots"]["agent-permission.toml"])
        lines = [l for l in result.report.splitlines() if l.startswith("network:")]
        self.assertEqual(1, len(lines), result.report)
        self.assertIn("allowlist", lines[0])

    def test_protected_full_empty_allow_domains_do_not_disable_network(self):
        text = 'mode = "full"\nworkspaces = ["/fake/apk-ws"]\n[always_allow]\ndomains = []\n'
        data = self.snippet(text)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertNotIn("network_proxy", data.get("features", {}))
        network = data["permissions"]["agent_permission_kit"]["network"]
        self.assertIs(True, network["enabled"])
        self.assertNotIn("domains", network)

    def test_normal_mode_only_enables_direct_network(self):
        data = self.snippet('mode = "normal"\nworkspaces = ["/fake/apk-ws"]\n')
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("on-request", data["approval_policy"])
        self.assertEqual("user", data["approvals_reviewer"])
        self.assertNotIn("network_proxy", data.get("features", {}))
        self.assertEqual({"enabled": True}, data["permissions"][G.PROFILE]["network"])

    def test_explicit_unrestricted_never_turns_on_proxy_for_selectors(self):
        for mode in ("normal", "full"):
            text = config(mode=mode, network_mode="unrestricted", allow={"domains": ["allow.example.org"]},
                          deny={"domains": ["deny.example.org"]})
            result = self.build(text, autonomy=True)
            data = tomllib.loads(result.snippet)
            self.assertNotIn("features", data)
            self.assertEqual({"enabled": True}, data["permissions"][G.PROFILE]["network"])
            self.assertIn("always_deny.domains[0]: not enforced", result.brief)

    def test_offline_has_no_proxy_or_domains(self):
        for mode in ("normal", "full"):
            for auto in (False, True):
                text = config(mode=mode, network_mode="offline", deny={"domains": ["x.example.org"]})
                result = self.build(text, autonomy=auto)
                data = tomllib.loads(result.snippet)
                self.assertNotIn("features", data)
                self.assertEqual({"enabled": False}, data["permissions"][G.PROFILE]["network"])
                self.assertIn("network: offline", result.brief)

    def test_explicit_network_table_keeps_full_sandbox_even_without_selector_keys(self):
        base = 'mode = "full"\nworkspaces = ["."]\n' + OPT_OUT_TAIL
        for mode in ("unrestricted", "offline"):
            data = self.snippet(base + f'[network]\nmode = "{mode}"\n')
            self.assertEqual(G.PROFILE, data["default_permissions"])
            self.assertEqual({"enabled": mode == "unrestricted"}, data["permissions"][G.PROFILE]["network"])

    def test_full_keeps_workspace_profile_with_network_keys(self):
        for text in (config(mode="full"), config(mode="full", deny={"domains": ["x.example.com"]})):
            for tail in ("", OPT_OUT_TAIL):
                result = self.build(text + tail, autonomy=True)
                data = tomllib.loads(result.snippet)
                self.assertEqual("agent_permission_kit", data["default_permissions"])
                self.assertEqual("never", data["approval_policy"])
                self.assertEqual("user", data["approvals_reviewer"])
                if tail:
                    self.assertIn("fallback", result.report)

    def test_full_emits_only_forbidden_rules(self):
        allow, deny = {"command_prefixes": [["fakecli"]]}, {"command_prefixes": [["fakebad"]]}
        texts = (config(mode="full", allow=allow, deny=deny),
                 'mode = "full"\nworkspaces = ["~/p"]\n[always_allow]\ncommand_prefixes = [["fakecli"]]\n'
                 '[always_deny]\ncommand_prefixes = [["fakebad"]]\n' + OPT_OUT_TAIL)
        for text in texts:
            rules = rules_in(self.build(text, autonomy=True).rules)
            self.assertEqual({("fakebad",): "forbidden"}, rules, text)

    def test_sandboxed_full_reports_allow_conflict_once(self):
        text = config(mode="full", allow={"command_prefixes": [["fakecli"], ["fakeother", "run"]]},
                      deny={"command_prefixes": [["fakebad"]]})
        result = self.build(text, autonomy=True)
        self.assertEqual("agent_permission_kit", tomllib.loads(result.snippet)["default_permissions"])
        lines = [l for l in result.report.splitlines() if l.startswith("conflict: Codex full always_allow")]
        self.assertEqual(1, len(lines), result.report)
        line = lines[0]
        for needle in ("fakecli", "fakeother", "network", "control-plane", "codex_allow_outside_sandbox"):
            self.assertIn(needle, line, needle)
        self.assertIn("outside the sandbox", line.lower())
        self.assertIn("execution is not guaranteed", line)
        rules = rules_in(result.rules)
        self.assertNotIn("allow", rules.values())
        self.assertEqual({("fakebad",): "forbidden"}, rules)

    def test_sandboxed_full_honors_explicit_outside_sandbox_choice(self):
        allow, deny = {"command_prefixes": [["fakecli"], ["fakeother", "run"]]}, {"command_prefixes": [["fakebad"]]}
        text = 'codex_allow_outside_sandbox = [["fakecli"]]\n' + config(mode="full", allow=allow, deny=deny)
        result = self.build(text, autonomy=True, destinations=(f"{DEST_ROOT}/agent_permission_kit.rules",))
        self.assertEqual({("fakebad",): "forbidden", ("fakecli",): "allow"}, rules_in(result.rules))
        data = tomllib.loads(result.snippet)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        fs = data["permissions"]["agent_permission_kit"]["filesystem"]
        self.assertEqual("read", fs[":workspace_roots"]["agent-permission.toml"])
        self.assertEqual("read", fs[f"{DEST_ROOT}/agent_permission_kit.rules"])
        lines = [l for l in result.report.splitlines() if l.startswith("conflict: Codex full always_allow")]
        self.assertEqual(1, len(lines), result.report)
        self.assertIn("fakeother", lines[0])
        self.assertNotIn("fakecli", lines[0])
        self.assertIn("codex_allow_outside_sandbox", lines[0])
        for ack in ('[["fakecli", "sub"]]', '[["fake"]]', '[["nope"]]', '[["fakebad"]]', '["fakecli"]', '"fakecli"',
                    '[["fakecli"], ["fakeother"]]'):
            with self.subTest(ack=ack), self.assertRaises(G.Failure):
                self.build(f"codex_allow_outside_sandbox = {ack}\n" + config(mode="full", allow=allow, deny=deny),
                           autonomy=True)

    def test_sandboxed_full_allow_conflict_respects_network_after_control_plane_opt_out(self):
        text = config(mode="full", network_mode="offline", allow={"command_prefixes": [["fakecli"]]}, tail=OPT_OUT_TAIL)
        self.assertIn("allowed_domains = []", text)
        result = self.build(text, autonomy=True)
        data = tomllib.loads(result.snippet)
        self.assertEqual("agent_permission_kit", data["default_permissions"])
        self.assertEqual("never", data["approval_policy"])
        self.assertFalse(data["permissions"]["agent_permission_kit"]["network"]["enabled"])
        self.assertNotIn("filesystem", result.snippet)
        lines = [l for l in result.report.splitlines() if l.startswith("conflict: Codex full always_allow")]
        self.assertEqual(1, len(lines), result.report)
        for needle in ("fakecli", "network", "codex_allow_outside_sandbox"):
            self.assertIn(needle, lines[0], needle)
        self.assertNotIn("allow", rules_in(result.rules).values())

    def test_auto_review_rejected(self):
        for tail in ('auto_review = true\n', 'guardian_subagent = true\n', 'approvals_reviewer = "auto_review"\n'):
            with self.assertRaises(G.Failure):
                self.build('mode = "normal"\nworkspaces = ["~/p"]\n' + tail, autonomy=True)
        with self.assertRaises(G.Failure):
            self.build(config(tail="[autonomy]\nauto_review = true\n"), autonomy=True)

    def test_sandbox_mode_never_with_default_permissions(self):
        texts = (config(mode="strict"), config(mode="normal"), config(mode="full"),
                 'mode = "full"\nworkspaces = ["~/p"]\n', 'mode = "full"\nworkspaces = ["~/p"]\n' + OPT_OUT_TAIL)
        for text in texts:
            data = self.snippet(text)
            self.assertFalse("sandbox_mode" in data and "default_permissions" in data, text)
            self.assertNotIn("sandbox_mode", data)

    def test_normal_explicit_domains_enable_network_proxy(self):
        text = config(mode="normal", domains=("base.example.com",), allow={"domains": ["extra.example.com"]})
        data = self.snippet(text)
        self.assertTrue(data["features"]["network_proxy"])
        hosts = data["permissions"]["agent_permission_kit"]["network"]["domains"]
        self.assertEqual({"base.example.com": "allow", "extra.example.com": "allow"}, hosts)

    def test_presets_validated_and_never_allow(self):
        expected = {"readonly_git": [("git", "status")],
                    "common_build": [("pytest",), ("npm", "test"), ("make", "test")]}
        for name, argvs in expected.items():
            result = self.build(f'presets = ["{name}"]\n' + config(mode="normal"), autonomy=True)
            rules = rules_in(result.rules)
            for argv in argvs:
                self.assertNotEqual("allow", rules.get(argv), argv)
                self.assertNotIn(argv, rules)
            self.assertNotIn("allow", rules.values())
            self.assertIn(f"presets: {name}", result.report)
            self.assertIn("covered by the sandbox under normal approval", result.report)
            self.assertEqual("prompt", rules[("rm",)])
            self.assertEqual("prompt", rules[("git", "push")])
        text = 'presets = ["readonly_git"]\n' + config(mode="normal")
        result = self.build(text, autonomy=True)
        self.assertNotIn(("git", "status"), rules_in(result.rules))
        self.assertIn("presets: readonly_git", result.report)
        with self.assertRaises(G.Failure):
            self.build('presets = ["nope"]\n' + config(), autonomy=True)


class AutonomyInstallerTest(Base):
    """install_codex.py --autonomy: independent fixed config layer file beside the rules file."""

    def test_default_and_preview_write_nothing_and_preview_shows_both_diffs(self):
        self.cfg()
        before = tree(self.tmp)
        preview = self.install("--target-dir", self.target, "--autonomy")
        self.assertEqual(0, preview.rc, preview)
        self.assertIn("PREVIEW", preview.out)
        self.assertIn(str(self.target / CONFIG_NAME), preview.out)
        self.assertIn(str(self.target / RULES_NAME), preview.out)
        self.assertIn('+approval_policy = "on-request"', section(preview.out, "CONFIG DIFF"))
        self.assertIn("+prefix_rule(", section(preview.out, "DIFF"))
        self.assertEqual(before, tree(self.tmp))
        plain = self.install("--target-dir", self.target, "--apply")
        self.assertEqual(0, plain.rc, plain)
        self.assertIsNone(section(plain.out, "CONFIG DIFF"))
        self.assertFalse((self.target / CONFIG_NAME).exists(), "no --autonomy: no config file")

    def test_apply_writes_both_files_with_backup_and_readback(self):
        self.cfg()
        rules_file, config_file = self.target / RULES_NAME, self.target / CONFIG_NAME
        config_file.write_text("# old fake layer\n", encoding="utf-8", newline="\n")
        other = (self.target / "other.rules").read_bytes()
        applied = self.install("--target-dir", self.target, "--autonomy", "--apply")
        self.assertEqual(0, applied.rc, applied)
        data = tomllib.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual("on-request", data["approval_policy"])
        fs = data["permissions"]["agent_permission_kit"]["filesystem"]
        self.assertEqual("read", fs[str(rules_file)])
        self.assertEqual("read", fs[str(config_file)])
        self.assertIn("verified", applied.out)
        backups = list(self.target.glob(CONFIG_NAME + ".*.bak"))
        self.assertEqual(["# old fake layer\n"], [b.read_text(encoding="utf-8") for b in backups])
        if os.name == "posix":
            self.assertEqual(0o600, stat.S_IMODE(backups[0].stat().st_mode))
        self.assertEqual([], list(self.target.glob(RULES_NAME + ".*.bak")))
        self.assertEqual(other, (self.target / "other.rules").read_bytes())
        again = self.install("--target-dir", self.target, "--autonomy", "--apply")
        self.assertEqual(0, again.rc, again)
        self.assertIn("no-op", again.out)
        self.assertEqual(1, len(list(self.target.glob(CONFIG_NAME + ".*.bak"))))

    def test_preflight_covers_both_files_and_input_may_not_collide_with_output(self):
        cfg_path = self.cfg()
        decoy = self.aux / "decoy.toml"
        decoy.write_text("# decoy\n", encoding="utf-8", newline="\n")
        with self.subTest(kind="symlink"):
            symlink(self.target / CONFIG_NAME, decoy)
            before = tree(self.tmp)
            self.assert_clean_failure(self.install("--target-dir", self.target, "--autonomy", "--apply"))
            self.assertEqual(before, tree(self.tmp), "rules file must not be written when the config target fails preflight")
            (self.target / CONFIG_NAME).unlink()
        for output in (CONFIG_NAME, RULES_NAME):
            (self.target / output).write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
            before = tree(self.tmp)
            flags = ("--autonomy", "--apply") if output == CONFIG_NAME else ("--apply",)
            result = self.run_tool(INSTALL, "--config", self.target / output, "--target-dir", self.target, *flags)
            self.assert_clean_failure(result)
            self.assertEqual(before, tree(self.tmp))


class AutonomyReportTest(unittest.TestCase):
    """Honest reporting of what --autonomy does and does not apply."""

    def build(self, text, **kw):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "agent-permission.toml")
            Path(path).write_text(text, encoding="utf-8", newline="\n")
            return G.build(path, autonomy=True, **kw)

    def test_strict_claims_no_profile_roots_or_hosts(self):
        result = self.build(config(mode="strict", workspaces=("/",), domains=("fake.example.com",),
                                   allow={"domains": ["fake2.example.com"]}))
        self.assertEqual({}, tomllib.loads(result.snippet))
        self.assertNotIn("added to the profile network allowlist", result.report)
        self.assertNotIn("broad workspace root", result.report)
        self.assertIn("not applied", result.report)

    def test_unsandboxed_full_reports_unrestricted_and_ignored_allows(self):
        text = 'mode = "full"\nworkspaces = ["/"]\n[always_allow]\ncommand_prefixes = [["fakecli"]]\n' + OPT_OUT_TAIL
        result = self.build(text)
        self.assertEqual(":danger-full-access", tomllib.loads(result.snippet)["default_permissions"])
        self.assertNotIn("allow", rules_in(result.rules).values())
        data = tomllib.loads(result.snippet)
        self.assertEqual("user", data["approvals_reviewer"])
        self.assertIn("unrestricted filesystem writes and network", result.report)
        self.assertIn("always_allow command prefix(es) ignored", result.report)
        self.assertNotIn("broad workspace root", result.report)

    def test_nonstrict_modes_force_user_reviewer(self):
        for mode in ("normal", "full"):
            self.assertEqual("user", tomllib.loads(self.build(config(mode=mode)).snippet)["approvals_reviewer"], mode)

    def test_opt_out_warns_once_with_consequences_and_wildcard_gap_is_noted(self):
        result = self.build(config(mode="normal", tail="[autonomy]\nprotect_control_plane = false\n"))
        lines = [l for l in result.report.splitlines() if "protect_control_plane = false" in l]
        self.assertEqual(1, len(lines))
        self.assertIn("agent-permission.toml", lines[0])
        self.assertIn("modify", lines[0])
        protected = self.build(config(mode="normal")).report
        self.assertIn("settings wildcard", protected)

    def test_full_opt_out_without_network_warns_once_for_unsandboxed_access(self):
        result = self.build('mode = "full"\nworkspaces = ["~/p"]\n' + OPT_OUT_TAIL)
        data = tomllib.loads(result.snippet)
        self.assertEqual(":danger-full-access", data["default_permissions"])
        self.assertNotIn("filesystem", result.snippet)
        self.assertNotIn("permissions", data)
        self.assertEqual(1, result.report.count("protect_control_plane = false"), result.report)
        lines = [l for l in result.report.splitlines() if "protect_control_plane = false" in l]
        self.assertEqual(1, len(lines))
        for needle in ("agent-permission.toml", "filesystem", "network"):
            self.assertIn(needle, lines[0], needle)
        self.assertIn("sandbox", lines[0].lower())


class CodexInstructionFilesTest(Base):
    """[autonomy] protect_instruction_files for the Codex adapter. False, under --autonomy with control-plane
    protection in normal or full, drops exactly AGENTS.md and CLAUDE.md from the profile read maps and keeps every
    other entry. Codex documents no instruction rules directory (it reads AGENTS.override.md, AGENTS.md and fallback
    names; .codex/rules holds command rules), so no standalone rules file is protected instead. True or absent is
    byte-identical, and protect_control_plane = false still wins."""

    KEY = "protect_instruction_files"
    FREED = ("AGENTS.md", "CLAUDE.md")
    DEST = (f"{DEST_ROOT}/agent_permission_kit.rules", f"{DEST_ROOT}/agent-permission-kit.config.toml")
    BARE_FULL = 'mode = "full"\nworkspaces = ["/fake/apk-ws"]\n'

    def toml(self, mode="normal", instruction=None, control=None, text=None, **kw):
        keys = [f"{k} = {str(v).lower()}\n" for k, v in (("protect_control_plane", control), (self.KEY, instruction))
                if v is not None]
        return (config(mode=mode, **kw) if text is None else text) + ("[autonomy]\n" + "".join(keys) if keys else "")

    def build(self, autonomy=True, destinations=(), **kw):
        return G.build(str(self.cfg(self.toml(**kw))), autonomy=autonomy, destinations=destinations)

    def outputs(self, result):
        return result.rules, result.snippet, result.report, result.brief, result.warnings

    def explanation(self, report):
        return [l for l in report.splitlines() if self.KEY in l]

    def fs(self, result):
        return tomllib.loads(result.snippet)["permissions"][G.PROFILE]["filesystem"]

    def test_false_removes_exactly_the_instruction_files_from_the_read_maps(self):
        cases = (("normal", None), ("full", None), ("full", self.BARE_FULL))
        for mode, text in cases:
            with self.subTest(mode=mode, bare=text is not None):
                on = self.build(mode=mode, text=text, destinations=self.DEST)
                off = self.build(mode=mode, text=text, destinations=self.DEST, instruction=False)
                on_fs, off_fs = self.fs(on), self.fs(off)
                expected = {k: v for k, v in on_fs[":workspace_roots"].items() if k not in self.FREED}
                self.assertEqual(expected, off_fs[":workspace_roots"])
                self.assertEqual(len(G.CONTROL_PLANE) - 2, len(off_fs[":workspace_roots"]))
                absolute = {k: v for k, v in on_fs.items() if k != ":workspace_roots"}
                self.assertEqual(absolute, {k: v for k, v in off_fs.items() if k != ":workspace_roots"})
                for dest in self.DEST:
                    self.assertEqual("read", off_fs[dest], "installer destinations are kept")
                dropped = [f'{G.literal(name)} = "read"' for name in self.FREED]
                self.assertEqual([l for l in on.snippet.splitlines() if l not in dropped], off.snippet.splitlines(),
                                 "exact line delta from the default snippet")
                self.assertEqual(on.rules, off.rules, "command rules are unchanged")

    def test_false_adds_no_standalone_rules_file(self):
        for mode in ("normal", "full"):
            with self.subTest(mode):
                on = self.build(mode=mode, destinations=self.DEST)
                off = self.build(mode=mode, destinations=self.DEST, instruction=False)
                self.assertLessEqual(set(self.fs(off)[":workspace_roots"]), set(self.fs(on)[":workspace_roots"]))
                self.assertLessEqual(set(self.fs(off)), set(self.fs(on)))
                for name in (".claude/rules", "agent-permission.md", "AGENTS.override.md", ".codex/rules/"):
                    self.assertNotIn(name, off.snippet, name)

    def test_false_updates_the_protection_count(self):
        n = len(G.CONTROL_PLANE)
        for mode in ("normal", "full"):
            with self.subTest(mode):
                on = self.build(mode=mode, destinations=self.DEST)
                off = self.build(mode=mode, destinations=self.DEST, instruction=False)
                for result, count in ((on, n), (off, n - 2)):
                    lines = [l for l in result.report.splitlines()
                             if l.startswith("autonomy: control-plane protection adds")]
                    self.assertEqual(1, len(lines), result.report)
                    self.assertTrue(lines[0].startswith(f"autonomy: control-plane protection adds {count} "
                                                        "workspace-relative and "), lines[0])
                on_line = next(l for l in on.report.splitlines() if l.startswith("autonomy: control-plane protection adds"))
                self.assertIn(on_line.replace(f"adds {n} ", f"adds {n - 2} ", 1), off.report.splitlines(),
                              "only the workspace-relative count changes")

    def test_false_reports_once_in_normal_and_full_default_and_verbose(self):
        for mode in ("normal", "full"):
            for flags in ((), ("--verbose",)):
                with self.subTest(mode=mode, flags=flags):
                    result = self.run_tool(GENERATE, "--config", self.cfg(self.toml(mode=mode, instruction=False)),
                                           "--autonomy", *flags)
                    self.assertEqual(0, result.rc, result)
                    report = section(result.out, "COVERAGE REPORT")
                    lines = self.explanation(report)
                    self.assertEqual(1, len(lines), report)
                    line = lines[0]
                    for phrase in ("AGENTS.md", "CLAUDE.md", "editable", "rule block", "live, direct approval", "already merged"):
                        self.assertIn(phrase, line, phrase)
                    self.assertRegex(line, r"no (standalone|separate) (instruction )?rules? file")
                    self.assertIn(f"{self.KEY} = true", line)
                    self.assertRegex(line, r"\b(keep|leave)\b")
                    self.assertRegex(line, r"manual(ly)?")
                    for wrong in ("agent-permission.md", ".claude/rules", ".codex/rules/"):
                        self.assertNotIn(wrong, line, "no instruction rules directory is documented for Codex")
                    self.assertEqual(1, report.count("rule block"), report)
                    self.assertFalse(any(self.KEY in l for l in result.err.splitlines()), result.err)

    def test_explicit_true_is_byte_identical_to_absence(self):
        texts = ((m, None) for m in ("strict", "normal", "full"))
        for mode, text in (*texts, ("full", self.BARE_FULL)):
            for control in (None, False):
                for autonomy in (False, True):
                    with self.subTest(mode=mode, bare=text is not None, control=control, autonomy=autonomy):
                        absent = self.build(autonomy, self.DEST if autonomy else (), mode=mode, text=text,
                                            control=control)
                        explicit = self.build(autonomy, self.DEST if autonomy else (), mode=mode, text=text,
                                              control=control, instruction=True)
                        self.assertEqual(self.outputs(absent), self.outputs(explicit))
        for flags in ((), ("--verbose",), ("--autonomy",), ("--autonomy", "--verbose")):
            with self.subTest(cli=flags):
                absent = self.run_tool(GENERATE, "--config", self.cfg(self.toml()), *flags)
                explicit = self.run_tool(GENERATE, "--config", self.cfg(self.toml(instruction=True)), *flags)
                self.assertEqual(0, absent.rc, absent)
                self.assertEqual((absent.out, absent.err), (explicit.out, explicit.err))

    def test_false_without_effect_leaves_output_unchanged(self):
        # Without --autonomy, and under strict, there is no profile protection for the switch to change.
        for mode in ("strict", "normal", "full"):
            for autonomy in (False, True):
                if autonomy and mode != "strict":
                    continue
                with self.subTest(mode=mode, autonomy=autonomy):
                    absent = self.build(autonomy, mode=mode)
                    off = self.build(autonomy, mode=mode, instruction=False)
                    self.assertEqual(self.outputs(absent), self.outputs(off))

    def test_non_boolean_values_are_rejected(self):
        for value in ('"secret_marker_value"', '"false"', "1", "0", "[]", "{}"):
            text = config(mode="normal") + f"[autonomy]\n{self.KEY} = {value}\n"
            for flags in ((), ("--autonomy",)):
                with self.subTest(value=value, flags=flags):
                    result = self.run_tool(GENERATE, "--config", self.cfg(text), *flags)
                    self.assert_clean_failure(result, secret="secret_marker")
                    self.assertIn(f"autonomy.{self.KEY}: must be true or false", result.err)
            with self.subTest(value=value, installer=True):
                before = tree(self.tmp)
                self.assert_clean_failure(self.install("--target-dir", self.target, "--autonomy", "--apply"),
                                          secret="secret_marker")
                self.assertEqual(before, tree(self.tmp), "an invalid value writes nothing")

    def test_protect_control_plane_false_wins(self):
        # normal and full with explicit network settings keep the workspace profile; the bare full config has no
        # network settings and becomes unsandboxed :danger-full-access.
        cases = (("normal", None, False), ("full", None, False), ("full", self.BARE_FULL, True))
        for mode, text, danger in cases:
            for flags in ((), ("--verbose",)):
                with self.subTest(mode=mode, unsandboxed=danger, flags=flags):
                    alone = self.run_tool(GENERATE, "--config",
                                          self.cfg(self.toml(mode=mode, text=text, control=False)), "--autonomy", *flags)
                    both = self.run_tool(GENERATE, "--config",
                                         self.cfg(self.toml(mode=mode, text=text, control=False, instruction=False)),
                                         "--autonomy", *flags)
                    self.assertEqual(0, both.rc, both)
                    for title in ("RULES", "TOML SNIPPET"):
                        self.assertEqual(section(alone.out, title), section(both.out, title), title)
                    self.assertEqual(alone.err, both.err)
                    snippet = tomllib.loads(section(both.out, "TOML SNIPPET"))
                    self.assertEqual(danger, snippet.get("default_permissions") == ":danger-full-access", snippet)
                    self.assertNotIn("filesystem", section(both.out, "TOML SNIPPET"))
                    self.assertEqual([], self.explanation(section(alone.out, "COVERAGE REPORT")))
                    lines = self.explanation(section(both.out, "COVERAGE REPORT"))
                    self.assertEqual(1, len(lines), lines)
                    self.assertIn("protect_control_plane = false wins", lines[0])
                    self.assertNotIn("rule block", section(both.out, "COVERAGE REPORT"))

    def test_installer_preview_keeps_its_destinations(self):
        rules_file, config_file = self.target / RULES_NAME, self.target / CONFIG_NAME
        for mode in ("normal", "full"):
            with self.subTest(mode):
                self.cfg(self.toml(mode=mode, instruction=False))
                before = tree(self.tmp)
                preview = self.install("--target-dir", self.target, "--autonomy")
                self.assertEqual(0, preview.rc, preview)
                self.assertEqual(before, tree(self.tmp), "preview writes nothing")
                diff = section(preview.out, "CONFIG DIFF")
                for path in (rules_file, config_file):
                    self.assertIn(f'+{G.literal(str(path))} = "read"', diff)
                for name in self.FREED:
                    self.assertNotIn(f'+{G.literal(name)} = "read"', diff)


if __name__ == "__main__":
    unittest.main()
