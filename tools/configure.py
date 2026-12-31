#!/usr/bin/env python3
"""Temporary, read-only permission workbench. Start in the target Git root."""

import sys

if sys.version_info < (3, 11):
    sys.exit("configure.py requires Python 3.11 or newer")
sys.dont_write_bytecode = True

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import threading
import tomllib
import webbrowser

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _common as C
import doctor
import inspect_local as inventory
import sync

LIMIT = 65536
HOST = "127.0.0.1"


def scan(args):
    """diagnose includes inventory. Only import closed choices, never source selectors."""
    repo = Path.cwd() if args.repo == "." else Path(C.clean_path(args.repo))
    home = Path.home()
    if not repo.is_dir() or C.check_chain(repo) is not None:
        raise ValueError
    defaults = dict(mode="normal", network="unrestricted", domains=[], autonomy=args.autonomy,
                    categories=list(C.BUILTIN), targets=[], mcp={},
                    scope="user" if args.scope == "user" else "project")
    source = "none"
    options = argparse.Namespace(**vars(args), target_dir=None)
    reference = "--config" if args.config else None
    if args.config is None:
        # Compare the standard policy automatically, but prefill only on explicit request.
        for scope, root in (("project", repo), ("user", home / ".config/agent-permission")):
            if args.scope in ("both", scope) and inventory.inspect_path(root, C.DEFAULT_CONFIG, "policy")["status"] != "missing":
                options.config = str(root / C.DEFAULT_CONFIG)
                reference = scope
                break
    try:
        data = sync.read_source(args.config) if args.config is not None else None
        report = doctor.diagnose(options, data)
        if args.config:
            cfg = C.parse(data, os.path.dirname(C.clean_path(args.config)))
            defaults.update(mode=cfg.mode, network=cfg.network_mode,
                            categories=[name for name in C.BUILTIN if name in cfg.cats],
                            targets=[name for name in data.get("sync_targets", []) if name in sync.CHOICES])
            source = "partial"
    except doctor.ERRORS:
        if options.config is None:
            raise
        options.config = None
        report = doctor.diagnose(options)
        source = "invalid"

    for platform in report["platforms"].values():
        for row in [platform, *platform["files"]]:
            if "mcp_servers" in row:
                # A path can be embedded in an otherwise plausible display name.
                names = row["mcp_servers"]
                row["mcp_servers"] = [n for n in names if "/" not in n or re.fullmatch(r"@[\w.-]+/[\w.-]+", n)]
                if row["mcp_servers"] != names:
                    row["status"] = "partial"
    servers = sorted({name for p in report["platforms"].values() for name in p["mcp_servers"]})
    # Inventory accepts more display names than the adapters can express.
    selectable = [name for name in servers if doctor.agy.MCP_DOUBLE.fullmatch(f"mcp__{name}__*")]
    defaults["mcp"] = dict.fromkeys(selectable, "inherit")
    manual = [name for name in selectable if not doctor.hermes_adapter.tool_name(f"mcp__{name}__*")]
    return dict(lang=args.lang, source=source, reference=reference, hermes_manual=manual,
                defaults=defaults, builtins=C.BUILTIN,
                servers=servers, **report)


def draft(choices, state):
    if not isinstance(choices, dict) or choices.keys() - state["defaults"].keys():
        raise ValueError
    values = state["defaults"] | choices
    targets, categories, mcp = (values[k] for k in ("targets", "categories", "mcp"))
    if (values["mode"] not in C.MODES or values["network"] not in C.NETWORK_MODES
            or type(values["autonomy"]) is not bool or values["scope"] not in ("project", "user")
            or state["scope"] not in ("both", values["scope"])
            or not isinstance(mcp, dict) or mcp.keys() - state["defaults"]["mcp"].keys()
            or any(action not in ("inherit", "ask", "deny") for action in mcp.values())):
        raise ValueError
    for items, known in ((targets, sync.CHOICES), (categories, C.BUILTIN)):
        if not isinstance(items, list) or len(set(items)) != len(items) or any(v not in known for v in items):
            raise ValueError
    lines = [f'mode = "{values["mode"]}"', 'workspaces = ["."]']
    if targets:
        lines.append("sync_targets = " + json.dumps(targets))
    lines += ["", "[network]", f'mode = "{values["network"]}"']
    if not isinstance(values["domains"], list):
        raise ValueError
    if values["domains"]:
        lines.append("allowed_domains = " + json.dumps(values["domains"]))
    if categories:
        lines += [""] + [f"[dangerous_categories.{cid}]" for cid in categories]
    for action, section in (("ask", "dangerous_categories.mcp_review.matchers"), ("deny", "always_deny")):
        tools = [f"mcp__{key}__*" for key in sorted(mcp) if mcp[key] == action]
        if tools:
            lines += ["", f"[{section}]", "tools = " + json.dumps(tools)]
    text = "\n".join(lines) + "\n"
    data = tomllib.loads(text)
    C.parse(data, ".")
    return values, text, data


def path_labels(repo, home):
    """Account for JSON/TOML escaping and the shell quoting inside Hermes YAML."""
    roots = {os.path.expanduser("~"): "~", str(home): "~", str(HERE.parent): "<kit>", str(repo): "<repo>"}
    if os.environ.get("CODEX_HOME"):
        roots.setdefault(os.environ["CODEX_HOME"], "~/.codex")
    labels = {}
    for root, label in roots.items():
        forms = {root, root.replace("\\", "/")}
        if re.match(r"^[a-zA-Z]:[\\/]", root):
            forms.add("//" + root[0].lower() + root[2:].replace("\\", "/"))
        for value in tuple(forms):
            quoted = shlex.quote(value)
            if quoted.startswith("'"):
                forms.add(quoted[1:-1])
        for form in forms:
            if len(form) > 1:
                for key in (form, C.literal(form)[1:-1], json.dumps(form)[1:-1],
                            json.dumps(form, ensure_ascii=False)[1:-1]):
                    labels[key] = label
    return sorted(labels.items(), key=lambda pair: -len(pair[0]))


def preview(choices, state, repo):
    values, text, data = draft(choices, state)
    home = Path.home()
    scope, auto = values["scope"], values["autonomy"]
    labels = path_labels(repo, home)

    def display(body):
        for prefix, label in labels:
            body = body.replace(prefix, label)
        return body

    products = {}
    for name, built, status in doctor.artifacts(data, str(repo / C.DEFAULT_CONFIG), auto, repo, scope,
                                               home if scope == "user" else repo):
        product = {key: display(getattr(built, key)) for key in ("rules", "snippet", "yaml", "report")
                   if hasattr(built, key)}
        products[name] = dict(product, summary=display(built.brief.splitlines()[-1]), status=status,
                              warnings=[display(w) for w in built.warnings])
    commands = {}
    if values["targets"]:
        python = "python" if os.name == "nt" else "python3"
        command = (f'{python} -B "<kit>/tools/sync.py" --config agent-permission.toml --scope {scope}'
                   f' --target {",".join(values["targets"])}' + (" --autonomy" if auto else ""))
        commands = {"preview": command, "apply": command + " --apply"}
    return dict(toml=text, platforms=products, commands=commands)


class Workbench(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Disconnected clients must not trigger traceback or path disclosure.
        print("Local request interrupted.", file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass  # Never log request targets, headers or parse errors.

    def send_error(self, code, *args, **kwargs):
        self.request_version = "HTTP/1.0"
        self.reply(code if code in (403, 404, 405) else 400)

    def reply(self, code, value=None):
        page = isinstance(value, bytes)
        body = value if page else json.dumps(value or {"status": code}).encode()
        self.send_response(code)
        self.send_header("Content-Type", ("text/html" if page else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", self.server.csp)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.request_version == "HTTP/0.9":
            self.send_error(400)
            return False
        authority = f"{HOST}:{self.server.server_port}"
        if self.headers.get_all("Host") != [authority]:
            self.send_error(403)
            return False
        origins = self.headers.get_all("Origin", [])
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        if (origins and origins != ["http://" + authority]
                or sites and sites != ["same-origin"] and not (self.path == "/" and sites == ["none"])):
            self.send_error(403)
            return False
        if self.path != "/":
            tokens = self.headers.get_all("X-APK-Token", [])
            # Browsers may omit Origin on same-origin GET. Require positive
            # evidence from at least one header and reject any disagreement.
            if (len(tokens) != 1 or not tokens[0].isascii()
                    or not secrets.compare_digest(tokens[0], self.server.session_key)
                    or not (origins or sites)):
                self.send_error(403)
                return False
        return True

    def do_GET(self):
        if self.path == "/":
            self.reply(200, self.server.page)
        elif self.path == "/api/state":
            self.reply(200, self.server.state)
        else:
            self.reply(404)

    def do_POST(self):
        lengths = self.headers.get_all("Content-Length", ["0"])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,6}", lengths[0]) or int(lengths[0]) > LIMIT):
            self.reply(400)
            return
        size = int(lengths[0])
        if self.path not in ("/api/preview", "/api/shutdown"):
            self.reply(404)
            return
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            if not raw and self.path == "/api/shutdown":
                raw = b"{}"
            choices = json.loads(raw.decode(), object_pairs_hook=inventory.unique_object,
                                 parse_constant=inventory.invalid_constant)
            if self.path == "/api/shutdown":
                if choices != {}:
                    raise ValueError
                self.reply(200)
                self.server.shutdown()
                return
            # The static rules parser uses a process-wide warnings filter on 3.11.
            with self.server.preview_lock:
                result = preview(choices, self.server.state, self.server.repo)
        except doctor.ERRORS:
            self.reply(400)
            return
        self.reply(200, result)


def main(argv=None):
    C.cli_output()
    parser = doctor.Parser(description=__doc__, prog="configure.py", allow_abbrev=False)
    parser.add_argument("--repo", default=".", metavar="DIR")
    parser.add_argument("--scope", choices=("project", "user", "both"), default="both")
    parser.add_argument("--config", metavar="PATH", help="prefill safe choices only and check drift")
    parser.add_argument("--autonomy", action="store_true")
    parser.add_argument("--lang", choices=("zh", "en"), default="en")
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        state = scan(args)
        page = (HERE / "configure.html").read_text(encoding="utf-8")
        with Workbench((HOST, args.port), Handler) as server:
            server.preview_lock = threading.Lock()
            server.state = state
            server.repo = Path(args.repo).absolute()
            server.session_key = secrets.token_urlsafe(24)
            nonce = secrets.token_urlsafe(18)
            server.csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                          "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
            server.page = page.replace("NONCE", nonce).replace("LANGUAGE", args.lang).encode()
            url = f"http://{HOST}:{server.server_port}/#{server.session_key}"
            print(url, flush=True)
            if not args.no_open:
                webbrowser.open(url)
            server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    except doctor.ERRORS:
        print("Cannot start workbench. Check repository, home and port.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
