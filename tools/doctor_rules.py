"""Evaluate a small, fixed set of examples. Rule text never enters the report."""

import ast
from pathlib import Path
import warnings

import _common as C
import codex_rule_check
import generate_antigravity as agy
import generate_codex as codex
import review_claude_code as claude

COMMANDS = {s: s for s in claude.ROUTINE if s not in claude.FILES}
COMMANDS.update({label: sample for sample, label in claude.DANGEROUS.items()})
DANGEROUS = tuple(claude.DANGEROUS.values())
RESTRICTED = (*claude.RESTRICTED, "prompt", "forbidden")
MCP = "MCP docs/read_page"


def literal_string(node, allowed_controls=""):
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and not C.has_control(node.value, allowed_controls))


def literal_examples(node):
    """Each example is a command string or a flat argv list, never a pattern union."""
    return isinstance(node, ast.List) and all(
        literal_string(item) or (isinstance(item, ast.List) and all(map(literal_string, item.elts)))
        for item in node.elts)


def prefixes(text):
    """Accept only literal prefix_rule calls. Never evaluate a Starlark expression."""
    with warnings.catch_warnings():
        # Even a parser warning can otherwise echo the source line to stderr.
        warnings.simplefilter("error")
        try:
            tree = ast.parse(text)
        except (SyntaxError, Warning, RecursionError, OverflowError):
            raise ValueError from None
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            raise ValueError
        call = node.value
        if not isinstance(call.func, ast.Name) or call.func.id != "prefix_rule" or call.args:
            raise ValueError
        fields = {kw.arg: kw.value for kw in call.keywords}
        if (len(fields) != len(call.keywords)
                or fields.keys() - {"pattern", "decision", "justification", "match", "not_match"}
                or ("justification" in fields and not literal_string(fields["justification"]))
                or any(not literal_examples(fields[k]) for k in ("match", "not_match") if k in fields)):
            raise ValueError
        pattern, decision = fields.get("pattern"), fields.get("decision")
        if (not isinstance(pattern, ast.List) or not pattern.elts
                or not all(literal_string(v, "\n\r\t") and v.value for v in pattern.elts)
                or not literal_string(decision) or decision.value not in codex.RANK):
            raise ValueError
        yield tuple(v.value for v in pattern.elts), decision.value


def codex_review(files, repo, home):
    samples = {k: tuple(v.split()) for k, v in COMMANDS.items()}
    samples.update(zip(("Read", "Write"), codex_rule_check.DOCUMENT_SAMPLES, strict=True))
    decisions = dict.fromkeys(samples, "unmatched")
    broad, allows = set(), set()
    unknown = False
    for row in files:
        if not row["path"].endswith("/*.rules"):
            continue
        root = home if row["path"].startswith("~/") else repo
        source = codex_rule_check.snapshot([("rules", root / ".codex/rules")])
        if source.errors or row["status"] not in ("found", "missing"):
            unknown = True
            row["status"] = "skipped"
        for raw in source.files.values():
            try:
                rules = list(prefixes(raw.decode("utf-8")))
            except ValueError:
                unknown = True
                row["status"] = "unparsed"
                continue
            for prefix, key in rules:
                if key == "allow" and len(prefix) == 1:
                    if prefix == ("git",):
                        broad.add("git")
                    elif C.code_exec_name(prefix):
                        broad.add("interpreter")
                for label, argv in samples.items():
                    if argv[:len(prefix)] != prefix:
                        continue
                    if label in DANGEROUS and key == "allow":
                        allows.add(label)
                    if codex.RANK[key] > codex.RANK.get(decisions[label], -1):
                        decisions[label] = key
    if unknown:
        decisions = dict.fromkeys(samples, "unknown")
    return {"samples": decisions, "broad": sorted(broad), "dangerous_allows": sorted(allows)}


def agy_matches(entry, sample, base, project, home):
    """Literal leading words, lexical file or directory targets and one synthetic MCP tool."""
    action = {"Read": "read_file", "Write": "write_file", MCP: "mcp"}.get(sample, "command")
    match = agy.RULE_RE.fullmatch(entry)
    if match and match[1] != action:
        return False
    if not agy.valid_rule(entry):
        return None
    target = match[2]
    if target == "*":
        return True
    if action == "command":
        words = target.split(" ")
        if not agy.cmd_ok(words):
            return None
        return sample.split()[:len(words)] == words
    if action == "mcp":
        match = agy.MCP_SLASH.fullmatch(target)
        if not match:
            return None
        server, tool = sample.removeprefix("MCP ").split("/")
        return match[1] == server and match[2] in (tool, "*")
    paths, reason = agy.path_targets(target.removeprefix("./"), [project.as_posix()])
    if reason:
        return None
    path = paths[0]
    anchor = home / path[2:] if path.startswith("~/") else Path(path)
    return (project / "README.md").is_relative_to(anchor)


def agy_broad(layer):
    for entry in layer.rules.get("allow", ()):
        if not agy.valid_rule(entry):
            continue
        action, target = agy.RULE_RE.fullmatch(entry).groups()
        if (target == "*" or (action == "mcp" and target.endswith("/*"))
                or (action in ("read_file", "write_file") and target in ("/", "~/"))
                or (action == "command" and target == "git")):
            yield action


def settings_review(platform, files, repo, home):
    """Reuse the Claude JSON loader and precedence, with a different matcher for agy."""
    is_agy = platform == "antigravity"
    matcher = agy_matches if is_agy else claude.matches
    samples = dict(COMMANDS)
    samples.update({name: name for name in (("Read", "Write", MCP) if is_agy else claude.FILES)})
    base, fragments, broad = [], [], set()
    for row in files:
        label = row["path"]
        if row["status"] == "missing" or not label.endswith(("settings.json", "settings.local.json")):
            continue
        prefix, relative = label.split("/", 1)
        path = (home if prefix == "~" else repo) / relative
        fragment = path.name in (agy.SETTINGS_NAME, claude.G.SETTINGS_NAME)
        anchor = path.parent if fragment or prefix == "~" else repo
        layer = claude.load("fragment" if fragment else "settings", path, anchor)
        if layer.error or row["status"] != "found":
            layer.error = True
            if row["status"] == "found":
                row["status"] = "unparsed"
        (fragments if fragment else base).append(layer)
        if is_agy:
            broad.update(agy_broad(layer))
        else:
            broad.update(layer.broad)
            if layer.bypass:
                broad.add("bypassPermissions")

    def evaluate(layers):
        return {label: claude.decision(layers, sample, repo, home, matcher=matcher)[0].lower()
                for label, sample in samples.items()}

    result = {"samples": evaluate(base + fragments), "broad": sorted(broad)}
    if fragments:
        result["without_fragments"] = evaluate(base)
    return result
