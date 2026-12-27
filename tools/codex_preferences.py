"""Offline first-run drafts. Accept complete, bounded phrases or an agent's data-only JSON."""

import json
import re

import codex_setup_core as core

# A key is a wizard category or an explicit tuple of command words.
PUBLISH = ("npm", "publish")
NAMES = {
    "delete_non_temp": ("删除", "删除文件", "删除命令", "删除操作", "删文件",
                        "delete", "delete files", "deleting files", "deletion"),
    "git_push": ("推送", "推送代码", "git 推送", "git push", "push", "pushing", "git pushes", "pushing code"),
    "git_commit": ("提交", "提交代码", "git 提交", "git commit", "commit", "commits", "committing", "git commits"),
    "dependencies": ("安装依赖", "依赖安装", "装依赖", "安装依赖包", "npm/pip 安装",
                     "dependency installs", "install dependencies", "installing dependencies"),
    "external_message": ("发消息", "发送消息", "外发", "外发消息", "对外发消息", "对外发送消息", "发送外部消息",
                         "messages", "external messages", "sending messages"),
    "payment": ("支付", "付款", "付款操作", "payment", "payments", "making payments"),
    "probe": ("验证命令", "无害验证命令", "桌面验证", "probe", "echo APK_ASK"),
    PUBLISH: ("npm publish", "发布 npm 包", "发布 npm 软件包", "publish npm packages", "publishing npm packages"),
}


def normalize(text):
    return re.sub(r"(?<=[一-鿿])\s+|\s+(?=[一-鿿])", "", " ".join(text.lower().split()))


ALIASES = {normalize(name): key for key, names in NAMES.items() for name in names}
ACTIONS = ("ask", "deny", "inherit")
# Match the entire phrase. Unrecognized qualifiers, exceptions and shell syntax cannot be dropped.
PATTERNS = (
    ("inherit", r"(?:don't ask|do not ask)(?: before| about)? (.+)"),
    ("inherit", r"(?:keep|leave) (.+) (?:unchanged|alone|as is|as they are)"),
    ("inherit", r"(?:沿用现状|沿用|不用问|无需询问|不要询问|不用询问|inherit )(.+)"),
    ("inherit", r"(.+?)(?:改为|改成)?(?:之前|前|时)?(?:沿用现状|保持原样|保持现状|沿用|照旧|不变|"
                r"(?:不需要|不用|不要|无需)(?:再|额外|先)?(?:问我|询问我|询问|确认|问))"),
    ("deny", r"(?:禁止|不允许|拦截|拒绝|不准|不许|不要执行|deny |block |forbid |never )(.+)"),
    ("deny", r"(.+?)(?:改为|改成|一律|直接)?(?:禁止|拦截|拒绝|不允许)"),
    ("ask", r"(?:ask|prompt|confirm)(?: me)?(?: before| for| about)? (.+)"),
    ("ask", r"(?:询问|先问我|先问|确认|每次询问)(.+)"),
    ("ask", r"(?:在)?(.+?)(?:改为|改成)?(?:之前|以前|前|时|的时候)?(?:都|一律)?(?:需要|要|必须)?先?"
            r"(?:问我一下|问我|问一下|问|询问我|询问|确认|让我确认|征求我的同意|征得我的同意)"),
)
CONTEXT = re.compile(
    r"(?:日常开发|正常开发)?(?:尽可能|尽量)自主(?:工作)?|leave everything else unchanged|"
    r"(?:其他|其余)(?:正常|日常)?(?:开发)?(?:操作)?"
    r"(?:不动|照旧|沿用现状|保持不变|不变|不用(?:额外)?(?:询问|问我|问))"
)


class DraftError(ValueError):
    """Report only the issue and position, never the user's original text."""

    def __init__(self, reason, position=None):
        super().__init__(reason)
        self.reason = reason
        self.position = position


def targets(subject, position):
    names = re.split(r"、|以及|和|与|及| and ", subject)
    result = []
    for name in names:
        key = ALIASES.get(name.strip())
        if key is None:
            if "临时" in name or "temp" in name or name.strip() in LIMITED["scope"][1]:
                raise DraftError("scope", position)
            if any(" ".join(prefix) in name for prefix in core.PREFIXES["dependencies"]):
                raise DraftError("dependencies", position)
            raise DraftError("unknown", position)
        result.append(key)
    return result


def clauses(line):
    for i, raw in enumerate(re.split(r"[，,。；;！？!?]|\.(?:\s+|$)", line), 1):
        text = normalize(raw.replace("’", "'"))
        if not text:
            continue
        text = re.sub(r"^(?:我希望|希望|我想要|我想|请|但是|但|but |please )", "", text).strip()
        text = re.sub(r"^codex(?=[一-鿿])", "", text)
        if not CONTEXT.fullmatch(text):
            yield i, text


def phrases(parts):
    for i, text in parts:
        for action, pattern in PATTERNS:
            match = re.fullmatch(pattern, text)
            if match:
                for key in targets(match[1], i):
                    yield key, action
                break
        else:
            for key in targets(text, i):
                yield key, None  # a named operation without a decision needs clarification


LIMITED = {
    "scope": ("delete_non_temp", {
        "删除临时文件", "删除非临时文件", "删除其他文件", "删除其它文件", "删除其余文件",
        "删临时文件", "删其他文件", "删非临时文件",
        *(f"{verb} {kind} files" for verb in ("delete", "deleting")
          for kind in ("temp", "temporary", "non-temp", "non-temporary", "other")),
    }),
    "dependencies": ("dependencies", {" ".join(words) for words in core.PREFIXES["dependencies"]}),
}


def limited_subject(text, subjects):
    plain = re.sub(r"^(?:只(?:在)?|仅(?:在)?|only )", "", text)
    if plain.removeprefix("问") in subjects:
        return True
    for _, pattern in PATTERNS:
        match = re.fullmatch(pattern, plain)
        if match and match[1].strip() in subjects:
            return True
    return False


def alternative(line, previous, reason):
    """Offer one explicit replacement for a known limitation. Never drop another clause."""
    if reason not in LIMITED:
        return None
    category, subjects = LIMITED[reason]
    remaining = []
    limited = False
    for i, text in clauses(line):
        if limited_subject(text, subjects):
            limited = True
        else:
            remaining.append((i, text))
    if not limited:
        return None
    try:
        items = list(phrases(remaining))
        if any(key == category for key, _ in items):
            return None
        draft = merge(items, previous) if items else previous.copy()
    except DraftError:
        return None
    return category, draft


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise DraftError("format")
    return fields


def agent_draft(line):
    try:
        data = json.loads(line, object_pairs_hook=unique_fields)
    except (json.JSONDecodeError, RecursionError):
        raise DraftError("format") from None
    if not isinstance(data, dict):
        raise DraftError("format")
    for action, names in data.items():
        if action not in ACTIONS or not isinstance(names, list):
            raise DraftError("format")
        for name in names:
            if not isinstance(name, str):
                raise DraftError("format")
            if name in core.CATEGORIES:
                yield name, action
            elif name.startswith("prefix:"):
                command = name.removeprefix("prefix:")
                words = tuple(command.split(" "))
                if core.validate_prefix(words, ()) or words[0].upper() in ("SAVE", "INSTALL", "BACK"):
                    raise DraftError("prefix")
                yield words, action
            else:
                raise DraftError("format")


def parse(line, previous=None):
    """Apply one complete edit in memory. None marks conflicts or missing actions."""
    line = line.strip()
    if not line or len(line) > 2048 or not line.isprintable():
        raise DraftError("input")
    return merge(agent_draft(line) if line.startswith("{") else phrases(clauses(line)), previous)


def merge(items, previous):
    updates = {}
    for key, action in items:
        if key in updates and updates[key] != action:
            action = None
        updates[key] = action
    if not updates:
        raise DraftError("empty")
    draft = {**(previous or {}), **updates}
    prefixes = []
    for key, action in draft.items():
        if isinstance(key, tuple) and action != "inherit":
            if core.validate_prefix(key, prefixes):
                raise DraftError("prefix")
            prefixes.append(key)
    return draft


def selections(draft):
    """Convert reviewed action rules only. The shared starter policy supplies network.mode for both flows."""
    if not draft or any(action not in ACTIONS for action in draft.values()):
        raise DraftError("unresolved")
    choices = {key: draft.get(key, "inherit") for key in core.CATEGORIES}
    extra = {key: value for key, value in draft.items() if isinstance(key, tuple) and value != "inherit"}
    return choices, extra


def chat_selections(raw):
    """One data-only JSON line, identical for chat preview and recheck."""
    try:
        line = raw.decode("utf-8").removesuffix("\n").removesuffix("\r")
    except UnicodeError:
        raise DraftError("format") from None
    if len(raw) > 8192 or len(line.splitlines()) != 1 or not line.lstrip().startswith("{"):
        raise DraftError("format")
    return selections(parse(line))


def recheck_chat(raw, review_id, *, kind, project=None, workspace=None):
    """Read-only drift check. The returned plan does not confer permission to write."""
    if (kind == "project" or workspace is not None) and not project:
        raise DraftError("scope")
    scope = core.resolve_scope(kind, project, workspace, user_only=kind == "user" and project is None)
    plan = core.preview(scope, *chat_selections(raw))
    if plan.review_id != review_id:
        raise DraftError("changed")
    return plan
