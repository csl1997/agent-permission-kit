"""Real loopback requests to the workbench in private, disposable roots."""

import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

if __package__:
    from .cli_runner import isolated_env, symlink
else:
    from cli_runner import isolated_env, symlink

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import _common as C
import configure
import doctor

AUTH_HEADER = "X-APK-Token"
SAMPLE = "private-" + uuid4().hex
PLATFORMS = {"codex", "claude_code", "antigravity", "hermes"}
# In addition to final byte checks, fail on attempted writes, transient files,
# browser processes or outbound connections anywhere in the server process.
AUDIT = """
import os, runpy, sys
def audit(event, args):
    if event in ("socket.connect", "socket.sendto", "subprocess.Popen", "webbrowser.open",
                 "os.system", "os.remove", "os.mkdir", "os.rmdir", "os.rename",
                 "os.link", "os.symlink", "os.chmod", "os.truncate", "os.utime"):
        os._exit(80)
    if event == "socket.bind" and args[1][0] != "127.0.0.1":
        os._exit(81)
    if event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
        os._exit(82)
sys.addaudithook(audit)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "fake repo's 例"
        self.home = self.root / "private home"
        self.config = self.repo / C.DEFAULT_CONFIG
        for folder in (self.repo, self.home):
            folder.mkdir(mode=0o700)
        if os.name == "posix":
            self.assertEqual(0o700, self.root.stat().st_mode & 0o777)
        self.env = isolated_env(dict(HOME=str(self.home), USERPROFILE=str(self.home),
                        TMPDIR=str(self.root), CODEX_HOME=str(self.root / "other-config"), PATH=""))
        private = dict(args=[SAMPLE], token=SAMPLE, env={"key": SAMPLE},
                       headers=dict(Authorization=SAMPLE), command=SAMPLE)
        self.put(self.home / ".codex/config.toml", f'[mcp_servers.search]\nargs = ["{SAMPLE}"]')
        self.put(self.repo / ".codex/rules" / doctor.codex.RULES_NAME,
                 f'prefix_rule(pattern = ["{SAMPLE}"], decision = "prompt")\n')
        self.put(self.repo / ".mcp.json", {"mcpServers": {
            "mail": private, "needs.review": private, "alias" + str(self.root): private}})
        self.put(self.repo / ".claude/settings.json", {
            "permissions": {"defaultMode": "manual", "deny": [f"Bash({SAMPLE})"]}, **private})
        self.put(self.home / ".gemini/config/mcp_config.json", {"mcpServers": {"pay": private}})
        self.put(self.home / ".hermes/config.yaml", f"mcp_servers:\n  docs:\n    command: {SAMPLE}\n")
        self.put(self.config, f'''mode = "strict"
workspaces = ["."]
sync_targets = ["codex", "{SAMPLE}"]
[network]
mode = "offline"
[always_allow]
command_prefixes = [["echo", "{SAMPLE}"]]
[dangerous_categories.git_push]
description = "{SAMPLE}"
''')

    def put(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8", newline="\n")

    def snapshot(self):
        return {p: (p.lstat().st_mtime_ns, p.read_bytes() if not p.is_symlink() and p.is_file() else None)
                for p in [self.root, *self.root.rglob("*")]}

    def start(self, *flags, audit=False):
        self.before = self.snapshot()
        args = ["-I", "-B"] if audit else ["-B"]
        if audit:
            args += ["-c", AUDIT]
        self.process = subprocess.Popen([sys.executable, *args, TOOLS / "configure.py", "--no-open",
                                         "--repo", self.repo, *flags], cwd=self.root, env=self.env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.finish, self.process, self.before)
        url = urlsplit(self.process.stdout.readline().decode().strip())
        self.assertEqual(("http", "127.0.0.1", "/", ""), (url.scheme, url.hostname, url.path, url.query))
        self.assertTrue(re.fullmatch(r"[\w-]{32}", url.fragment))
        self.port = url.port
        self.session_key = url.fragment
        self.headers = {"Origin": "http://" + url.netloc, "Sec-Fetch-Site": "same-origin",
                        AUTH_HEADER: self.session_key, "Content-Type": "application/json"}

    def finish(self, process, before):
        if process.poll() is None:
            process.kill()
        out, err = process.communicate(timeout=5)
        self.assertTrue(out == err == b"", "Unexpected server output")
        self.assertEqual(before, self.snapshot())

    def request(self, path="/api/state", *, body=None, headers=None, status=200, extra=(), method=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            fields = self.headers.copy()
            for key, value in (headers or {}).items():
                if value is None:
                    fields.pop(key, None)
                else:
                    fields[key] = value
            conn.putrequest(method or ("GET" if body is None else "POST"), path, skip_host="Host" in fields)
            if body is not None:
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                fields.setdefault("Content-Length", str(len(body)))
            for key, value in [*fields.items(), *extra]:
                conn.putheader(key, value)
            conn.endheaders(body)
            response = conn.getresponse()
            raw = response.read().decode()
            self.assertEqual(status, response.status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            csp = response.getheader("Content-Security-Policy")
            for part in ("default-src 'none'", "connect-src 'self'", "form-action 'none'",
                         "frame-ancestors 'none'", "base-uri 'none'", "script-src 'nonce-"):
                self.assertIn(part, csp)
            self.assertNotIn("unsafe-", csp)
            for marker in (SAMPLE, str(self.root), str(TOOLS.parent), self.session_key, "Authorization",
                           '"env":', '"headers":', '"args":', '"token":', "Traceback"):
                self.assertFalse(marker in raw, "Private value in HTTP response")
            self.assertEqual(self.before, self.snapshot())
            return raw if path == "/" and status == 200 else json.loads(raw)
        finally:
            conn.close()

    def stop(self, interrupt=False):
        if interrupt:
            self.process.send_signal(signal.SIGINT)
        else:
            self.request("/api/shutdown", body={})
        self.assertEqual(self.process.wait(timeout=5), 0)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=2).close()

    def test_windows_drive_redaction_including_claude_anchors(self):
        labels = dict(configure.path_labels(r"D:\repo 例", r"C:\local dir"))
        for path in (r"D:\repo 例", "D:/repo 例", "//d/repo 例"):
            self.assertEqual("<repo>", labels[path])
            self.assertEqual("<repo>", labels[json.dumps(path)[1:-1]])
        self.assertEqual("~", labels["//c/local dir"])

    def test_inventory_drift_safe_preload_and_shutdown_under_audit(self):
        self.start("--config", self.config, "--lang", "zh", "--autonomy", audit=True)
        page = self.request("/", headers={"Origin": None, "Sec-Fetch-Site": "none", AUTH_HEADER: None})
        self.assertIn('lang="zh"', page)
        self.assertNotIn("prefix_rule(", page)
        for ui in ("关闭工作台", "Close workbench", "approval_mode", "disabled_tools", "clipboard.writeText",
                   "agent-permission.toml", "Full skips confirmation", "本人确认", "createObjectURL"):
            self.assertIn(ui, page)
        self.assertNotRegex(page, r"(?i)https?://|@import|<script[^>]*\bsrc=|innerHTML|localStorage|sessionStorage")
        state = self.request(headers={"Origin": None})
        self.assertEqual(set(state["platforms"]), PLATFORMS)
        self.assertTrue(state["static_only"])
        self.assertIn("dangerous_unprotected", state["summary"])
        self.assertEqual(len(state["drift"]["targets"]), 8)
        self.assertIn("drifted", state["summary"]["drift"])
        self.assertEqual(state["servers"], ["docs", "mail", "needs.review", "pay", "search"])
        initial = state["defaults"]
        self.assertEqual(initial["mcp"], dict.fromkeys(("docs", "mail", "pay", "search"), "inherit"))
        self.assertTrue(initial["autonomy"])
        self.assertEqual((initial["mode"], initial["network"]), ("strict", "offline"))
        self.assertEqual(initial["targets"], ["codex"])
        self.assertEqual(initial["categories"], ["git_push"])
        self.assertNotIn("prefix_rule(", json.dumps(state))
        self.assertIn("<repo>/", json.dumps(state))
        self.assertIn("~/", json.dumps(state))
        result = self.request("/api/preview", body=initial)
        self.assertNotIn("always_allow", result["toml"])
        self.assertIn("--autonomy", result["commands"]["preview"])
        self.stop()

    def test_all_modes_network_and_autonomy_round_trip(self):
        self.start("--scope", "both", "--lang", "en")
        self.assertTrue(self.request()["drift"]["enabled"])
        for mode in C.MODES:
            for network in C.NETWORK_MODES:
                for auto in (True, False):
                    with self.subTest(mode=mode, network=network, auto=auto):
                        domains = ["docs.example.org"] if network == "allowlist" else []
                        result = self.request("/api/preview", body=dict(
                            mode=mode, network=network, domains=domains, autonomy=auto, scope="user",
                            targets=["codex", "hermes"], mcp={"mail": "ask", "pay": "deny", "docs": "inherit"}))
                        policy = tomllib.loads(result["toml"])
                        cfg = C.parse(policy, str(self.repo))
                        self.assertEqual((cfg.mode, cfg.network_mode, cfg.allowlist), (mode, network, domains))
                        self.assertEqual(cfg.cats["mcp_review"]["tools"], ["mcp__mail__*"])
                        self.assertEqual(cfg.deny["tools"], ["mcp__pay__*"])
                        self.assertNotIn("docs__*", result["toml"])
                        self.assertNotIn("#", result["toml"])
                        self.assertEqual(policy["sync_targets"], ["codex", "hermes"])
                        commands = result["commands"]
                        self.assertNotIn("--apply", commands["preview"])
                        self.assertIn("--scope user --target codex,hermes", commands["preview"])
                        self.assertEqual("--autonomy" in commands["preview"], auto)
                        self.assertEqual(commands["apply"], commands["preview"] + " --apply")
                        products = result["platforms"]
                        self.assertEqual(set(products), PLATFORMS)
                        for product in products.values():
                            self.assertTrue(product["summary"].startswith("summary:"))
                            self.assertTrue(product["report"])
                        self.assertEqual("prefix_rule(" in products["codex"]["rules"], mode != "full")
                        tomllib.loads(products["codex"]["snippet"])
                        self.assertNotIn("mcp__mail", products["codex"]["rules"])
                        self.assertIn("pre_tool_call", products["hermes"]["yaml"])
                        for key, ask, deny in (("claude_code", "mcp__mail__*", "mcp__pay__*"),
                                               ("antigravity", "mcp(mail/*)", "mcp(pay/*)"),
                                               ("hermes", "mcp_mail_*", "mcp_pay_*")):
                            obj = json.loads(products[key]["snippet"])
                            perms = obj.get("permissions", obj)
                            self.assertEqual(ask in str(perms.get("ask")), mode != "full")
                            self.assertIn(deny, str(perms["deny"]))
        self.stop()

    def test_scope_and_minimal_inherit(self):
        self.start("--scope", "project", "--port", "0")
        state = self.request()
        self.assertEqual(state["servers"], ["mail", "needs.review"])
        self.assertEqual(state["defaults"]["mode"], "normal")
        result = self.request("/api/preview", body={"categories": [], "mcp": {"mail": "inherit"}})
        self.assertEqual(tomllib.loads(result["toml"]), {"workspaces": ["."], "mode": "normal",
                                                         "network": {"mode": "unrestricted"}})
        self.assertFalse(result["commands"])
        self.request("/api/preview", body={"scope": "user"}, status=400)
        self.stop()

    def test_invalid_policy_and_cross_site_rejections(self):
        self.put(self.config, f'{SAMPLE} = "{SAMPLE}"\nmode = "full"\nworkspaces = ["."]')
        self.start("--config", self.config)
        self.assertEqual(self.request()["source"], "invalid")
        self.assertIn('mode = "normal"', self.request("/api/preview", body={})["toml"])
        for path, body in (("/", None), ("/api/state", None), ("/api/preview", {}), ("/api/shutdown", {})):
            for fields in ({"Host": "attacker.invalid"}, {"Host": "127.0.0.1:0"},
                           {"Origin": "https://attacker.invalid"}, {"Origin": "null"},
                           {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
                self.request(path, headers=fields, body=body, status=403)
            self.request(path, extra=[("Host", "attacker.invalid")], body=body, status=403)
            if path != "/":
                for fields in ({AUTH_HEADER: None}, {AUTH_HEADER: "wrong"}, {AUTH_HEADER: "é"},
                               {"Origin": None, "Sec-Fetch-Site": None}):
                    self.request(path, headers=fields, body=body, status=403)
                for key in (AUTH_HEADER, "Origin", "Sec-Fetch-Site"):
                    self.request(path, extra=[(key, self.headers[key])], body=body, status=403)
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as client:
            client.sendall(f"GET /\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode())
            with client.makefile("rb") as response:
                self.assertIn(b" 400 ", response.readline())
                self.assertIn(b"Content-Security-Policy:", response.read())
        self.request("/api/unknown", status=404)
        self.request("/api/state", method="OPTIONS", status=400)
        self.stop()

    def test_allowlist_requires_new_domains_and_linked_config_is_not_followed(self):
        self.put(self.config, f'''mode = "strict"
workspaces = ["."]
[network]
mode = "allowlist"
allowed_domains = ["{SAMPLE}.example.org"]
''')
        with self.subTest(kind="symlink"):
            link = self.repo / "linked.toml"
            symlink(link, self.config)
            self.start("--config", link)
            self.assertEqual(self.request()["source"], "invalid")
            self.stop()
        self.start("--config", self.config)
        initial = self.request()["defaults"]
        self.assertEqual(initial["network"], "allowlist")
        self.assertEqual(initial["domains"], [])
        self.request("/api/preview", body=initial, status=400)
        self.request("/api/preview", body={"domains": ["example.org"]})
        self.stop()

    def test_both_falls_back_to_user_drift_and_reports_partial_mcp_coverage(self):
        self.config.rename(self.root / "other.toml")
        self.put(self.home / ".config/agent-permission" / C.DEFAULT_CONFIG, 'mode="strict"\nworkspaces=["."]')
        self.put(self.repo / ".mcp.json", {"mcpServers": {"two__parts": {}, "@scope/example": {}}})
        self.start()
        state = self.request()
        self.assertEqual(state["reference"], "user")
        self.assertTrue(state["drift"]["enabled"])
        self.assertEqual(state["hermes_manual"], ["two__parts"])
        self.assertIn("@scope/example", state["servers"])
        self.request("/api/preview", body={"mcp": {"@scope/example": "ask"}}, status=400)
        self.stop()

    def test_strict_body_and_schema_no_reflection(self):
        self.start()
        for body in (b"[", b"\xff", b'{"mode":"full","mode":"normal"}', b'{"domains":[NaN]}', [],
                     {"mode": SAMPLE}, {"categories": ["unknown"]}, {"autonomy": 1},
                     {"network": "allowlist"}, {"domains": [SAMPLE]}, {"targets": ["codex", "codex"]},
                     {"mcp": {"mail": "allow"}}, {"mcp": {"unscanned": "deny"}},
                     {"mcp": {"needs.review": "ask"}}, {"config": SAMPLE}, {"apply": True}):
            self.request("/api/preview", body=body, status=400)
        for fields in ({"Transfer-Encoding": "chunked"}, {"Content-Length": "-1"},
                       {"Content-Length": str(configure.LIMIT + 1)}):
            self.request("/api/preview", body=b"", headers=fields, status=400)
        self.request("/api/preview", body={}, extra=[("Content-Length", "2")], status=400)
        self.request("/api/shutdown", body={"apply": True}, status=400)
        self.stop()

    @unittest.skipUnless(os.name == "posix", "POSIX interrupt")
    def test_interrupt_closes_user_scope_and_session_expires(self):
        self.start("--scope", "user")
        prior = self.session_key
        self.assertEqual(self.request()["servers"], ["docs", "pay", "search"])
        self.stop(interrupt=True)
        port = self.port
        self.start("--scope", "user", "--port", str(port))
        self.assertEqual(self.port, port)
        self.assertTrue(prior != self.session_key)
        self.request(headers={AUTH_HEADER: prior}, status=403)
        self.stop()
