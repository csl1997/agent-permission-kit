"""Synthetic local journal and policy. No agent or real configuration required."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

if __package__:
    from .cli_runner import isolated_env, run_cli, symlink
else:
    from cli_runner import isolated_env, run_cli, symlink

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import apk_observe as obs
import suggest

END = "2026-06-20"
MIDNIGHT = int(datetime.fromisoformat(END).replace(tzinfo=timezone.utc).timestamp()) * 1000
SAMPLE = "sensitive-input"
AUDIT = """
import os, runpy, sys
def check(event, args):
    if event in ("os.mkdir", "os.rmdir", "os.remove", "os.rename", "os.chmod", "os.utime",
                 "os.truncate", "os.link", "os.symlink", "os.system", "subprocess.Popen", "socket.connect"):
        os._exit(91)
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
        os._exit(92)
sys.addaudithook(check)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class Suggestions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / obs.FILE
        self.config = self.root / "policy.toml"
        self.env = isolated_env(dict(HOME=str(self.root), APK_LOG_DIR=str(self.root), APK_PROJECT="example"))
        self.rows = []

    def policy(self, text):
        self.config.write_text('mode = "normal"\nworkspaces = ["."]\n' + text, encoding="utf-8", newline="\n")
        self.env["APK_POLICY"] = str(self.config)

    def add(self, cat="routine_git_read", n=5, event="approved", origin="rule", **fields):
        for _ in range(n):
            row = dict(v=1, at=MIDNIGHT-1, platform="hermes", source="cli", project=obs.digest("example"),
                       op=obs.digest(len(self.rows)), category=cat, event=event, origin=origin)
            self.rows.append(row | fields)

    def save(self):
        self.path.write_bytes(b"".join((json.dumps(r) + "\n").encode() for r in self.rows))

    def cli(self, *args, ok=True, real=False):
        self.save()
        p = run_cli(TOOLS / "suggest.py", "--end", END, *args, cwd=self.root, env=self.env, text=True, real=real)
        for private in (SAMPLE, str(self.root), self.root.as_posix()):
            self.assertNotIn(private, p.stderr + p.stdout)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        self.assertEqual(p.stderr if ok else p.stdout, "")
        return p.stdout

    def report(self, *args):
        return json.loads(self.cli("--format", "json", *args))

    def test_wilson_and_exact_gate(self):
        self.assertIsNone(suggest.wilson_lower(0, 0))
        self.assertEqual(0, suggest.wilson_lower(0, 5))
        self.assertAlmostEqual(5 / (5 + 1.96**2), suggest.wilson_lower(5, 5))
        self.assertAlmostEqual(0.2365895936, suggest.wilson_lower(5, 10))
        self.add(n=4)
        self.assertEqual("insufficient", self.report()["groups"][0]["kind"])
        self.add(n=1)
        self.assertEqual("insufficient", self.report("--min-confidence", "0.57")["groups"][0]["kind"])
        self.assertEqual("preset", self.report("--min-confidence", str(suggest.wilson_lower(5, 5)))["groups"][0]["kind"])

    def test_percentages_only_in_text(self):
        self.add(n=6)
        self.assertIn("approval_rate=100.0%  wilson_lower=61.0%", self.cli("--format", "text"))
        group, = self.report()["groups"]
        self.assertEqual(1.0, group["approval_rate"])
        self.assertAlmostEqual(6 / (6 + 1.96**2), group["wilson_lower"], places=14)

    def test_only_human_votes_and_independent_diagnostics(self):
        self.add(n=2)
        self.rows += self.rows.copy()
        for event in ("auto", "shared", "timeout", "cancelled", "unknown", "request_gap"):
            self.add(n=8, event=event)
        result = self.report()
        group, = result["groups"]
        self.assertEqual((2, 1, 8, 8, 8), tuple(group[k] for k in ("human_votes", "approval_rate", "auto", "shared", "request_gaps")))
        self.assertEqual("insufficient", group["kind"])
        self.assertEqual(["wait", "gap"], [d["kind"] for d in result["diagnostics"]])
        self.assertNotIn("toml", group)
        self.add("other", 1, "request_gap")
        gap = self.report()["groups"][0]
        self.assertIsNone(gap["approval_rate"])
        self.assertIsNone(gap["wilson_lower"])

    def test_veto_even_with_many_approvals(self):
        for cat, event in (("routine_git_read", "denied"), ("git_stage", "blocked")):
            self.add(cat, 40)
            self.add(cat, 1, event)
        groups = self.report()["groups"]
        self.assertEqual(["refused", "refused"], [g["kind"] for g in groups])
        self.assertEqual([1.0, 40/41], [g["approval_rate"] for g in groups])
        self.assertTrue(all("toml" not in g for g in groups))

    def test_policy_exclusions_and_high_risk_opt_in(self):
        for cat in (*suggest.common.BUILTIN, obs.category_id("release")):
            self.add(cat)
        self.assertTrue(all(g["kind"] == "excluded" for g in self.report()["groups"]))
        self.policy('''[dangerous_categories.release.matchers]
tools = ["sensitive-input"]
[learning]
enabled = false
categories_opt_in = ["payment","git_push","release"]
categories_excluded = ["git_push","routine_git_read"]
''')
        self.add()
        result = self.report()
        self.assertIn("learning.enabled = false", result["notice"])
        self.assertIn("Hard rule 1", result["notice"])
        groups = {g["category"]: g for g in result["groups"]}
        for cat in ("payment", "release"):
            self.assertFalse(groups[cat]["excluded"])
            self.assertIn("HIGH RISK", groups[cat]["message"])
        for cat in ("routine_git_read", "git_push"):
            self.assertTrue(groups[cat]["excluded"])
        self.assertTrue(all("toml" not in g for g in groups.values()))

    def test_majority_and_unknown_origins(self):
        for cat, origin in (("routine_git_read", "sandbox"), ("routine_build_test", "escalation"),
                            ("git_stage", "unknown")):
            self.add(cat, 3, origin=origin)
            self.add(cat, 2)
        self.add("other", 3)
        self.add("other", 3, origin="sandbox")
        groups = {g["category"]: g for g in self.report()["groups"]}
        self.assertEqual(["sandbox", "escalation", "unknown", "unknown"],
                         [groups[k]["kind"] for k in ("routine_git_read", "routine_build_test", "git_stage", "other")])
        self.assertIn("workspaces", groups["routine_git_read"]["message"])
        self.assertTrue(all("toml" not in g for g in groups.values()))

    def test_unanswered_requests_cannot_supply_rule_majority(self):
        self.add(origin="sandbox")
        self.add(n=6, event="request")
        self.rows += [row | {"event": "timeout"} for row in self.rows[-6:]]
        group, = self.report()["groups"]
        self.assertEqual((6, 0, 5), (group["origin_rule"], group["vote_origin_rule"], group["human_votes"]))
        self.assertEqual("unknown", group["kind"])
        self.assertNotIn("toml", group)

    def test_custom_names_do_not_impersonate_routine_buckets(self):
        self.add(obs.category_id("routine_git_read"))
        self.add(obs.category_id("unmatched"))
        self.policy('[dangerous_categories.routine_git_read.matchers]\ntools = ["sensitive-input"]\n'
                    '[learning]\ncategories_opt_in = ["routine_git_read"]')
        groups = self.report()["groups"]
        self.assertEqual({"custom:routine_git_read", obs.category_id("unmatched")}, {g["category"] for g in groups})
        self.assertTrue(all("toml" not in g for g in groups))

    def test_linked_journal_refused(self):
        target = self.root / SAMPLE
        target.write_bytes(b"private")
        symlink(self.path, target)
        p = run_cli(TOOLS / "suggest.py", cwd=self.root, env=self.env, text=True)
        self.assertEqual((1, ""), (p.returncode, p.stdout))
        self.assertNotIn(SAMPLE, p.stderr)
        self.assertEqual(b"private", target.read_bytes())

    def test_presets_stage_and_advice_expiration_from_now(self):
        self.policy("[learning]\nenabled = true\nsuggestion_ttl_days = 3")
        for name in ("routine_git_read", "routine_build_test", "git_stage"):
            self.add(name)
        now = datetime.now(timezone.utc)
        groups = self.report()["groups"]
        self.assertEqual(["git add", "common_build", "readonly_git"], [g["target"] for g in groups])
        for group in groups:
            expires = datetime.fromisoformat(group["suggestion_expires"])
            self.assertEqual(timedelta(), expires.utcoffset())
            self.assertLess(abs((expires-now).total_seconds() - 3*86400), 5)
            data = tomllib.loads(group["toml"])
            if group["kind"] == "stage":
                self.assertEqual([["git", "add"]], data["always_allow"]["command_prefixes"])
            else:
                self.assertEqual([group["target"]], data["presets"])

    def test_duplicate_preset_and_allow_and_active_rule_redirect_to_doctor(self):
        for cat in (*suggest.PRESET_FOR, "git_stage"):
            self.add(cat)
        for rule in ('[always_allow]\ncommand_prefixes = [["git","add"]]',
                     '[[learned_rules]]\nargv = ["git","add"]\nmatch = "prefix"\nexpires = 2999-01-01T00:00:00Z'):
            self.policy('presets = ["common_build","readonly_git"]\n' + rule)
            for g in self.report()["groups"]:
                self.assertEqual("drift", g["kind"])
                self.assertIn("doctor.py", g["message"])
                self.assertNotIn("toml", g)
        self.policy('[[learned_rules]]\nargv = ["git","add"]\nexpires = 2000-01-01T00:00:00Z')
        self.assertEqual("stage", self.report()["groups"][0]["kind"])

    def test_exact_git_add_does_not_cover_staging_files(self):
        self.add("git_stage")
        for match in ("", 'match = "exact"'):
            with self.subTest(match=match):
                self.policy(f'[[learned_rules]]\nargv = ["git","add"]\n{match}\nexpires = 2999-01-01T00:00:00Z')
                group, = self.report()["groups"]
                self.assertEqual("stage", group["kind"])
                self.assertEqual([["git", "add"]], tomllib.loads(group["toml"])["always_allow"]["command_prefixes"])

    def test_never_override_conflicting_policy(self):
        self.add("git_stage")
        self.add()
        self.policy('[always_deny]\ncommand_prefixes = [["git","add","--all"]]\n'
                    '[dangerous_categories.private.matchers]\ncommand_prefixes = [["git","log"]]')
        self.assertEqual(["conflict", "conflict"], [g["kind"] for g in self.report()["groups"]])

    def test_coarse_categories_never_supply_commands(self):
        for cat in ("python_run", "shell_script", "redirect_write", "document_write", "other", "unclassified"):
            self.add(cat)
        groups = self.report()["groups"]
        self.assertEqual(6, len(groups))
        self.assertTrue(all(g["kind"] == "friction" and "toml" not in g for g in groups))
        for text in (self.cli(), self.cli("--lang", "zh")):
            self.assertNotIn("learned_rules]", text)
            self.assertNotIn("command_prefixes", text)

    def test_window_privacy_and_bilingual_cli(self):
        self.add(n=1, at=MIDNIGHT)
        self.add(n=1, at=MIDNIGHT-14*suggest.report.DAY, project=obs.digest("hidden"))
        self.add(n=1, at=MIDNIGHT-14*suggest.report.DAY-1)
        self.add(n=1, extra=SAMPLE)
        result = self.report()
        self.assertEqual((14, 5, 0.55, 7, 1), tuple(result[k] for k in
                         ("days", "min_samples", "min_confidence", "suggestion_ttl_days", "invalid_lines")))
        g, = result["groups"]
        self.assertEqual((obs.digest("hidden")[:8], 1), (g["project"], g["approved"]))
        self.assertEqual([], self.report("--days", "1")["groups"])
        self.assertIn("Read only", self.cli(real=True))
        self.assertIn("仅供分析", self.cli("--lang", "zh", real=True))
        self.assertIn("样本", self.report("--lang", "zh")["groups"][0]["message"])

    def test_unknown_learning_key_rejected_without_echo(self):
        self.add()
        self.save()
        self.policy(f'[learning]\ncategory_excluded = ["routine_git_read", "{SAMPLE}"]')
        p = run_cli(TOOLS / "suggest.py", "--end", END, cwd=self.root, env=self.env, text=True)
        self.assertEqual((1, ""), (p.returncode, p.stdout))
        self.assertTrue(p.stderr)
        for private in ("category_excluded", "routine_git_read", SAMPLE, str(self.root), "Traceback"):
            self.assertNotIn(private, p.stderr)

    def test_invalid_inputs_never_echo_values(self):
        for key, value in (("--end", SAMPLE), ("--end", "2025-1-1"), ("--days", "0"), ("--days", "15"),
                           ("--min-samples", "0"), ("--min-confidence", "nan"), ("--min-confidence", "1"),
                           ("--min-confidence", "0"), ("--min-samples", SAMPLE), ("--policy", SAMPLE),
                           ("--directory", SAMPLE), ("--lang", SAMPLE), ("--format", SAMPLE)):
            with self.subTest(key=key, value=value):
                self.cli(key, value, ok=False)
        for entry in ('enabled = "sensitive-input"', 'categories_excluded = [1]', 'categories_opt_in = true',
                      'suggestion_ttl_days = false', 'suggestion_ttl_days = 0'):
            self.policy("[learning]\n" + entry)
            self.cli(ok=False)
        for entry in ('learning = 1', 'presets = ["sensitive-input"]', 'sensitive-input = 1', 'bad = '):
            self.policy(entry)
            self.cli(ok=False)

    def test_real_process_no_write_attempts_even_with_corruption(self):
        self.add()
        self.policy("[learning]\nenabled = true")
        self.save()
        with self.path.open("ab") as stream:
            stream.write(b"malformed-sensitive-input\n\xff\n")
        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.root.iterdir()}
        before = snapshot()
        p = subprocess.run([sys.executable, "-I", "-B", "-c", AUDIT, TOOLS / "suggest.py",
                            "--end", END, "--format", "json"], cwd=self.root, env=self.env,
                           capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual((0, ""), (p.returncode, p.stderr))
        self.assertEqual(before, snapshot())
        self.assertNotIn(SAMPLE, p.stdout)
        self.assertEqual(2, json.loads(p.stdout)["invalid_lines"])


if __name__ == "__main__":
    unittest.main()
