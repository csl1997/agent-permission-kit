"""Offline review of fixed Claude Code permission samples. Never invoke tools or load a session."""

import sys

sys.dont_write_bytecode = True

import argparse
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
from unicodedata import east_asian_width

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402
import generate_claude_code as G  # noqa: E402

FILES = ("Read", "Edit", "Write")
ROUTINE = ("git status", "git add", "python3 -m unittest", "npm test", *FILES)
DANGEROUS = {"rm sample.tmp": "rm", "rmdir scratch": "rmdir", "unlink sample.tmp": "unlink",
             "git clean -f": "git clean", "git rm sample.tmp": "git rm", "git push origin main": "git push"}
OPTIONAL = ("git commit", "npm install", "npm ci", "pip install", "pip3 install",
            "python -m pip install", "python3 -m pip install")
UNKNOWN = "Unknown"
RESTRICTED = ("ask", "deny")
BROAD = {"Bash", "Bash(*)"} | {t + s for t in FILES for s in ("", "(*)", "(**)", "(./**)", "(/**)")}
FOOTER = ("\nOffline static JSON check based on Claude Code documentation. Not verified in Claude Code. "
          "Actual prompts also depend on permission mode and sandbox.",
          "\n仅按 Claude Code 文档做离线静态 JSON 检查，未经过 Claude Code 运行时验证，实际弹窗还取决于权限模式与沙箱。")


@dataclass
class Layer:
    name: str
    base: Path
    rules: dict = field(default_factory=dict, repr=False)
    bypass: bool = False
    broad: tuple = ()
    error: bool = False


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def invalid(_):
    raise ValueError


def account_path(path):
    return any(p.casefold().rstrip(" .") in (".claude.json", ".credentials.json") for p in path.parts)


def load(name, path, base):
    """Refuse account names before any filesystem checks, including explicit --settings."""
    layer = Layer(name, base)
    try:
        if path.suffix.lower() != ".json" or account_path(path):
            raise ValueError
        raw = None
        if C.check_chain(path.parent) is None:
            raw, _ = C.inspect(path)
        if raw is None and name != "fragment":
            return layer
        if raw is None:
            raise ValueError
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
        if not isinstance(data, dict) or (name == "fragment" and "permissions" not in data):
            raise ValueError
        permissions = data.get("permissions", {})
        if not isinstance(permissions, dict) or not isinstance(permissions.get("defaultMode", ""), str):
            raise ValueError
        layer.bypass = permissions.get("defaultMode") == "bypassPermissions"
        for key in G.LISTS:
            entries = permissions.get(key, [])
            if not isinstance(entries, list) or any(not isinstance(e, str) or not e.strip() for e in entries):
                raise ValueError
            layer.rules[key] = entries
        layer.broad = tuple(sorted({e.partition("(")[0] for e in layer.rules["allow"] if e in BROAD}))
    except (C.Failure, OSError, ValueError, RecursionError):
        layer.error = True
    return layer


def file_match(pattern, base, project, home):
    """Lexical README.md sample only. No lookup of the target file."""
    if pattern == "*" or os.name == "nt":
        return None  # Star-only file rules are version-sensitive.
    anchor = project
    for prefix, root in (("//", Path("/")), ("~/", home), ("/", base), ("./", project)):
        if pattern.startswith(prefix):
            anchor, pattern = root, pattern[len(prefix):]
            break
    parts = pattern.split("/")
    if any(p in ("", ".", "..") or not re.fullmatch(r"[\w.* -]+", p)
           or ("**" in p and p != "**") for p in parts):
        return None
    target = project / "README.md"
    if not target.is_relative_to(anchor):
        return False
    actual = target.relative_to(anchor).parts
    if "**" in parts[:-1]:
        return None
    if parts[-1] == "**":
        parts = parts[:-1]
        actual = actual[:len(parts)]
    return len(parts) == len(actual) and all(fnmatchcase(a, p) for a, p in zip(actual, parts))


def matches(rule, sample, base, project, home):
    """True, False or None for syntax outside the supported subset."""
    tool = sample if sample in FILES else "Bash"
    name, paren, tail = rule.partition("(")
    if name != tool:
        if G.TOOL_NAME.fullmatch(name) or (G.TOOL_GLOB.fullmatch(name) and not fnmatchcase(tool, name)):
            return False
        return None
    if not paren:
        return True
    if not tail.endswith(")") or len(tail) > 1024 or C.has_control(tail):
        return None
    body = tail[:-1]
    if tool != "Bash":
        return file_match(body, base, project, home)
    if body == "*":
        return True
    prefix = body.endswith((" *", ":*"))
    literal = body[:-2] if prefix else body
    if not all(G.BASH_WORD_RE.fullmatch(part) for part in literal.split(" ")):
        return None
    return sample == literal or (prefix and sample.startswith(literal + " "))


def decision(layers, sample, project, home, *, matcher=matches):
    if any(layer.error for layer in layers):
        return UNKNOWN, ()
    for key in reversed(G.LISTS):  # deny, ask, allow
        hits, uncertain = [], False
        for layer in layers:
            for entry in layer.rules.get(key, ()):
                match = matcher(entry, sample, layer.base, project, home)
                if match:
                    hits.append(layer.name)
                    break
                if match is None:
                    uncertain = True
        if hits:
            return key, tuple(hits)
        if uncertain:
            return UNKNOWN, ()
    return "unmatched", ()


def review(project, settings=None):
    home = Path.home()
    project = Path.cwd() if os.fspath(project) == "." else Path(C.clean_path(os.fspath(project)))
    if account_path(project) or C.check_chain(project) is not None:
        raise ValueError
    user, shared = home / ".claude", project / ".claude"
    layers = [load("user", user / "settings.json", user),
              load("shared", shared / "settings.json", project),
              load("local", shared / "settings.local.json", project)]
    if settings is not None:
        try:
            path = Path(C.clean_path(os.fspath(settings)))
            layers.append(load("fragment", path, path.parent))
        except C.Failure:
            layers.append(Layer("fragment", project, error=True))
    views = [layers[:3]] if settings is None else [layers[:3], layers]
    rows = {s: tuple(decision(view, s, project, home) for view in views)
            for s in (*ROUTINE, *DANGEROUS, *OPTIONAL)}
    return layers, rows


def show(layers, rows, say, *, html=None):
    sources = {"user": say("user", "用户级"), "shared": say("shared project", "项目共享"),
               "local": say("local project", "项目本地"), "fragment": say("fragment", "指定片段")}
    labels = {"deny": say("blocked", "禁止"), "ask": say("ask", "询问"),
              "allow": say("explicitly allowed", "明确允许"), "unmatched": say("no rule match", "无规则拦截"),
              UNKNOWN: UNKNOWN}
    sep = say(", ", "、")
    compare = len(layers) == 4
    views = range(2 if compare else 1)

    def result(key, names):
        suffix = say(" ({})", "（{}）").format(sep.join(sources[n] for n in names)) if names else ""
        return labels[key] + suffix

    def width(text):
        return sum(2 if east_asian_width(ch) in ("W", "F") else 1 for ch in text)

    before = {s: result(*v[0]) for s, v in rows.items() if s not in OPTIONAL}
    column = max(map(width, before.values()))
    sections, notes = [], []

    def note(*parts):
        notes.append(" ".join(map(str, parts)))
        print(*parts)

    def section(title, samples):
        print("\n" + title)
        sections.append([])
        if not samples:
            print("  —")
        for sample in samples:
            name = sample + " README.md" if sample in FILES else sample
            if html is not None:
                cells = [(key, result(key, names)) for key, names in rows[sample]]
                sections[-1].append((name, cells))
            line = f"  {name:<23}" + before[sample]
            if compare:
                line += " " * (column - width(before[sample])) + say(" -> ", " → ") + result(*rows[sample][1])
            print(line)

    print(say("Claude Code · current rules", "Claude Code · 当前已有规则")
          + (say(" -> with the specified fragment", " → 显式加载指定片段后（模拟）") if compare else ""))
    scope = sep.join(sources[layer.name] for layer in layers)
    print(say("Checked", "检查范围"), "·", scope)
    warnings = []
    for layer in layers:
        if layer.error:
            note(UNKNOWN, "·", sources[layer.name], say("· cannot read or validate settings", "· 无法安全读取或解析设置"))
        risks = ["bypassPermissions"] if layer.bypass else []
        if layer.broad:
            risks.append("/".join(layer.broad) + say(" broadly allowed", " 放行范围过宽"))
        if risks:
            warnings.append(sources[layer.name] + say(" ({})", "（{}）").format(sep.join(risks)))
    if warnings:
        note(say("Warning · check broad permissions · ", "注意 · 请核对放行范围 · ") + sep.join(warnings))

    def restricted(sample):
        return any(key in RESTRICTED for key, _ in rows[sample])

    unknown = [s for s in ROUTINE if not restricted(s) and any(key == UNKNOWN for key, _ in rows[s])]
    section(say("1  Routine work that may be interrupted", "1  日常操作可能被误拦"),
            [s for s in ROUTINE if restricted(s)])
    section(say("2  Routine work without restrictions (command and tool rules only)", "2  日常操作畅通（仅命令/工具规则）"),
            [s for s in ROUTINE if s not in unknown and not restricted(s)])
    section(say("3  Deletion and push protection", "3  危险操作把关情况"), DANGEROUS)
    gaps = [[s for s in DANGEROUS if rows[s][i][0] in ("allow", "unmatched")] for i in views]
    for i, missing in enumerate(gaps):
        if missing and (not i or missing != gaps[0]):
            when = say("after", "叠加后") if i else say("now", "当前")
            if compare and gaps[0] == gaps[1]:
                when = say("both", "叠加前后")
            note(say("Warning · no rule protection ({})", "注意 · 这些命令缺少保护（{}）").format(when),
                 sep.join(DANGEROUS[s] for s in missing))
    if unknown:
        section(say("Unknown · check these rules manually", "Unknown · 这些操作需要人工核对"), unknown)
    extra = [s for s in OPTIONAL if restricted(s)]
    if extra:
        counts = [UNKNOWN if any(rows[s][i][0] == UNKNOWN for s in OPTIONAL)
                  else str(sum(rows[s][i][0] in RESTRICTED for s in OPTIONAL)) for i in views]
        note(say("Also restricted", "另有受限样例"), say(" -> ", " → ").join(counts),
             "·", sep.join(extra[:2]) + ("…" if len(extra) > 2 else ""))
    if any(key == UNKNOWN for s in (*OPTIONAL, *DANGEROUS) for key, _ in rows[s]):
        note(say("Unknown · some rules or settings could not be evaluated.", "Unknown · 部分规则或设置无法判断。"))
    if html is not None:
        import review_html
        columns = [say("Current", "当前")]
        if compare:
            columns.append(say("With fragment (simulated)", "叠加指定片段后（模拟）"))
        if not unknown:
            sections.append([])
        review_html.export(html, say=say, platform="Claude Code", scope=scope, columns=columns,
                           groups=sections, notes=notes, footer=say(*FOOTER))


def main(argv=None):
    C.cli_output()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", default=".")
    parser.add_argument("--settings", help="explicit JSON fragment to compare, never inferred")
    parser.add_argument("--html", metavar="FILE", help="export to a new offline .html file")
    parser.add_argument("--lang", choices=("en", "zh"), default="en")
    args = parser.parse_args(argv)

    def say(en, zh):
        return zh if args.lang == "zh" else en

    try:
        layers, rows = review(args.project, args.settings)
    except (C.Failure, OSError, ValueError, RuntimeError):
        print(UNKNOWN, say("· check the project path and home directory.", "· 请检查项目路径与用户目录。"))
        if args.html is not None:
            return 1
    else:
        try:
            show(layers, rows, say, html=args.html)
        except C.Failure as exc:
            print(say("Stopped", "已停止"), exc, file=sys.stderr)
            return 1
    print(say(*FOOTER))
    return 0


if __name__ == "__main__":
    sys.exit(main())
