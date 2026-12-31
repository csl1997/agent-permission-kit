#!/usr/bin/env python3
"""First-run Codex wizard. Preview by default. Python 3.11+, no dependencies."""

import sys

if sys.version_info < (3, 11):
    sys.exit("setup_codex.py requires Python 3.11 or newer")
sys.dont_write_bytecode = True

import argparse
import os
from pathlib import Path
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C  # noqa: E402
import codex_preferences as preferences  # noqa: E402
import codex_review as review  # noqa: E402
import codex_setup_core as core  # noqa: E402

# No native 'allow'. Inherit leaves the platform's existing restrictions in place.
OPTIONS = {
    "delete_non_temp": ("Deletion commands (including temp files)", "删除命令（也会匹配临时文件）"),
    "git_push": ("Git push", "Git 推送"),
    "external_message": ("Send messages [text only]", "外发消息 [仅行为文本]"),
    "payment": ("Payments [text only]", "付款 [仅行为文本]"),
    "git_commit": ("Git commit", "Git 提交"),
    "dependencies": ("Common npm/pip installs", "常用 npm/pip 安装"),
    "probe": ("Desktop test: echo APK_ASK", "桌面验证用 echo APK_ASK"),
}
CHOICES = {"1": "ask", "2": "deny", "3": "inherit"}


def choose(label, default, say, custom=False):
    codes = "12" if custom else "123"
    hint = next((k for k, v in CHOICES.items() if v == default), "")
    while True:
        answer = input(f"  {label}  [{hint or '/'.join(codes)}] > ").strip() or hint
        if answer in CHOICES and answer in codes:
            return CHOICES[answer]
        print(say("Choose a number", "请输入选项编号"), "/".join(codes))


def questionnaire(say):
    print(say("1 Ask   2 Deny   3 Inherit (no kit gate)   Enter = default",
              "1 询问   2 禁止   3 沿用现状（不加规则）   回车保留括号内默认值"))
    choices = {key: choose(say(*label), core.DEFAULTS[key], say) for key, label in OPTIONS.items()}
    extra = {}
    print(say("Optional custom prefixes, e.g. npm publish. No secrets, flags or shell syntax.",
              "可选自定义前缀，例如 npm publish。只填命令与子命令，不填密钥、参数或脚本。"))
    while True:
        line = input(say("  Prefix (Enter to finish) > ", "  命令前缀（直接回车结束）> ")).strip()
        if not line:
            return choices, extra
        tokens = tuple(line.split())
        error = core.validate_prefix(tokens, extra)
        if error == "syntax":
            print(say("Use simple words separated by spaces.", "请用空格分开简单命令词。"))
            continue
        if error == "overlap":
            print(say("Overlaps another prefix. Use its menu option or the advanced TOML workflow.",
                      "与其他前缀重叠。请使用对应菜单项或高级 TOML 流程。"))
            continue
        extra[tokens] = choose(say("1 Ask   2 Deny", "1 询问   2 禁止"), "ask", say, custom=True)


def menu(prompt, options, default, say):
    print(prompt)
    for code, label in options.items():
        print(f"  {code}  {say(*label)}")
    while True:
        answer = input(f"  [{default}] > ").strip() or default
        if answer in options:
            return answer
        print(say("Choose a number", "请输入选项编号"), "/".join(options))


def select_scope(args, say):
    print(say("\n1/5  Scope", "\n1/5  安装范围"))
    kind = args.scope
    if not kind:
        if args.pilot or args.defaults or args.guarded or args.check or args.verify:
            kind = "project"
        else:
            code = menu(say("Where should the rules apply?", "希望规则用在哪些项目？"), {
                "1": ("This Git project only (requires trust)", "仅当前 Git 项目（需信任项目）"),
                "2": ("All projects using this Codex home", "所有共用此 Codex 用户目录的项目"),
            }, "1", say)
            kind = "user" if code == "2" else "project"
    scope = core.resolve_scope(kind, args.project, args.workspace,
                               user_only=args.draft_stdin and kind == "user" and args.project is None)
    if kind == "user":
        print(say("All projects · shared user policy, including future projects using this Codex home.",
                  "用户级 · 共享策略，影响使用此 Codex 用户目录的现有和未来项目。"))
    else:
        print(say("Project only · trusted Git root", "项目级 · 仅限受信任的 Git 根目录"), scope.project)
    print(say("  Policy  ", "  个人策略"), scope.config)
    print(say("  Rules   ", "  命令规则"), scope.rules)
    print(say("Undo a new install by moving this rules file outside active rules folders and restarting Codex.",
              "撤销新安装时，把上面的规则文件移出所有生效的规则目录，重启 Codex。策略可保留。"))
    return scope


DRAFT_ERRORS = {
    "input": ("Use one short line.", "请用一行简短描述。"),
    "unknown": ("Unrecognized operation or condition. Rephrase or type ? for Codex help.",
                "无法判断操作或限定条件。请换个说法，或输入 ? 查看如何请 Codex 整理。"),
    "scope": ("Deletion rules also cover temp files. This wizard cannot make an exception.",
              "删除规则也覆盖临时文件，向导无法单独排除它们。"),
    "dependencies": ("The install preset covers multiple npm/pip commands. Use advanced setup for a subset.",
                     "安装依赖预设覆盖多条 npm/pip 命令。只限制其中一条需使用高级配置。"),
    "format": ("Invalid draft. Type ? for the supported format.", "草案格式不支持，输入 ? 查看格式。"),
    "prefix": ("Unsafe or overlapping prefix. Use separate simple command words.",
               "命令前缀格式不安全或有重叠。请只使用简单命令词。"),
    "empty": ("Name at least one operation.", "请至少说出一项具体操作。"),
}


def draft_help(say):
    print(say("Optional prompt for your own Codex conversation. Replace the brackets yourself.",
              "可把下方提示词复制到 Codex 对话，替换括号中的内容。"))
    print(say("Use agent-permission to turn [my preferences] into a first-run wizard draft. "
              "Clarify ambiguity. Return only one JSON line. Do not write, run commands or approve.",
              "请用 agent-permission 将【我的偏好】整理成首次配置向导草案。有歧义先问我，"
              "最后只返回一行 JSON。不要写文件、运行命令或代我批准。"))
    print(say("Use ask, deny or inherit with lists of these keys or prefix:command words.",
              "用 ask、deny、inherit 分组。每组是由以下类别或 prefix:命令前缀组成的数组。"))
    print("  " + ", ".join(core.CATEGORIES))
    print('  {"ask":["git_push"],"deny":["prefix:npm publish"],"inherit":["git_commit"]}')


def draft_label(key, say):
    return say(*OPTIONS[key]) if key in OPTIONS else " ".join(key)


def offer_alternative(line, previous, reason, say):
    proposal = preferences.alternative(line, previous, reason)
    if proposal is None:
        return None
    key, draft = proposal
    if key == "delete_non_temp":
        print(say("Native prefixes cannot check who created a file. Separate behavior instructions allow "
                  "cleanup only of the agent's own verified disposable scratch work, never deliverables.",
                  "命令前缀无法判断文件来源。另行启用行为规则后，助手可自行清理本任务专用目录里"
                  "由它创建、确认未改动且可丢弃的材料。代码和交付物不算临时文件。"))
    print(say("Other recognized choices stay in the draft. This change applies to the entire group.",
              "保留其他已识别的选择。以下选项会替换这一组的限定条件。"))
    print("  " + " · ".join(" ".join(prefix) for prefix in core.PREFIXES[key]))
    answer = menu(draft_label(key, say), {
        "1": ("Ask for every listed prefix", "这组命令前缀全部先问"),
        "2": ("Deny every listed prefix", "这组命令前缀全部禁止"),
        "3": ("Inherit · no added protection, Codex may still ask", "沿用 · 不新增这组保护，Codex 仍可能询问"),
        "0": ("Discard this line and rephrase", "不用这行，重新描述"),
    }, "0", say)
    if answer == "0":
        return None
    draft[key] = CHOICES[answer]
    return draft


def read_draft(previous, say):
    while True:
        line = input(say("Preferences (? for help, Enter to go back) > ",
                         "偏好（? 查看帮助，回车返回）> ")).strip()
        if not line:
            return previous
        if line in ("?", "？"):
            draft_help(say)
            continue
        try:
            draft = preferences.parse(line, previous)
        except preferences.DraftError as exc:
            position = f" #{exc.position}" if exc.position else ""
            print(say("Line not applied", "本行未采用") + position, say(*DRAFT_ERRORS[exc.reason]))
            draft = offer_alternative(line, previous, exc.reason, say)
            if draft is None:
                continue
        for key, value in draft.items():
            if value is None:
                print(say("Missing or conflicting choice · 1 Ask  2 Deny  3 Inherit",
                          "缺少选择或前后冲突 · 1 询问  2 禁止  3 沿用"))
                draft[key] = choose(draft_label(key, say), None, say)
        return draft


def describe_rules(say):
    print(say("Describe common operations in one line or paste a Codex draft. Local only. No secrets.",
              "直接用一句话描述常见操作，或粘贴 Codex 草案。仅在本地解析，请勿输入密钥。"))
    print(say("  Ask before deleting files and pushing, leave commits alone, deny npm publish.",
              "  例如：删除和推送先问我，提交照旧，禁止发布 npm 包。"))
    print(say("Unspecified actions inherit. Inherit adds no rule and Codex may still ask.",
              "未提及的操作沿用现状。「不用问」只表示不新增规则，Codex 仍可能询问。"))
    draft = read_draft({}, say)
    while draft:
        print(say("\nDraft · no files written", "\n配置草案 · 尚未写入文件"))
        keys = [*core.CATEGORIES, *(key for key in draft if isinstance(key, tuple))]
        actions = {"ask": say("Ask", "询问"), "deny": say("Deny", "禁止"), "inherit": say("Inherit", "沿用")}
        for i, key in enumerate(keys, 1):
            print(f"  {i}  {actions[draft.get(key, 'inherit')]:<8} {draft_label(key, say)}")
        answer = menu(say("Review the draft", "核对草案"), {
            "1": ("Compare rules without writing", "接受草案，查看规则对比（不写入）"),
            "2": ("Describe changes, keep other choices", "继续描述修改，未提及的选择保留"),
            "3": ("Edit one item", "单独改一项"),
            "4": ("Start a new draft", "重新描述"),
            "0": ("Return to presets", "返回规则菜单"),
        }, "1", say)
        if answer == "1":
            return preferences.selections(draft)
        if answer == "0":
            return None
        if answer in ("2", "4"):
            draft = read_draft(draft if answer == "2" else {}, say)
            continue
        number = input(say("Item number > ", "要修改的序号 > ")).strip()
        if number in {str(i) for i in range(1, len(keys) + 1)}:
            key = keys[int(number) - 1]
            print(say("1 Ask  2 Deny  3 Inherit", "1 询问  2 禁止  3 沿用"))
            draft[key] = choose(draft_label(key, say), draft.get(key, "inherit"), say)
    return None


def select_rules(args, say):
    print(say("\n2/5  Choose rules", "\n2/5  选择规则"))
    if args.draft_stdin:
        try:
            return preferences.chat_selections(sys.stdin.buffer.read(8193))
        except preferences.DraftError:
            raise C.Failure([say("Use one unambiguous JSON draft. No approval or scope fields.",
                                 "请提供一行无冲突的 JSON 草案，不能包含批准或安装范围。")]) from None
    if args.guarded:
        return core.GUARDED, {}
    if args.pilot or args.defaults:
        return (core.PILOT if args.pilot else core.DEFAULTS), {}
    options = {
        "1": ("Trial · deletion, push, commit, npm/pip installs and a harmless probe",
              "试用 · 删除、推送、提交、常见 npm/pip 安装及无害验证命令"),
        "2": ("Basic · deletion and Git push", "基础 · 删除与 Git 推送"),
        "3": ("Customize · ask, deny or inherit, plus custom prefixes", "自选 · 询问、禁止、沿用或自定义前缀"),
        "4": ("Describe preferences or paste a Codex draft", "直接描述偏好，或粘贴 Codex 草案"),
        "5": ("Block deletion commands and Git push · inherit commits and installs",
              "禁止删除命令和 Git 推送 · 提交和安装依赖沿用现状"),
    }
    while True:
        choice = menu(say("How should Codex handle commands?", "希望 Codex 怎么处理这些操作？"), options, "1", say)
        if choice in ("1", "2"):
            return (core.PILOT if choice == "1" else core.DEFAULTS), {}
        if choice == "3":
            return questionnaire(say)
        if choice == "5":
            return core.GUARDED, {}
        result = describe_rules(say)
        if result is not None:
            return result


ISSUES = {
    "missing": ("not found on PATH", "在 PATH 中找不到 codex"),
    "unresolved": ("cannot locate the layer", "无法定位此规则层"),
    "unreadable": ("layer unreadable or unsafe to open", "规则层不可读或无法安全打开"),
    "timeout": ("rule check timed out", "规则检查超时"),
    "shell": ("Bash check failed. This CLI may lack executable path resolution.",
              "Bash 样例检查失败，当前 CLI 可能不支持解析可执行文件路径。"),
    "scratch": ("check the retained apk-task- directory in temporary storage",
                "临时副本未能安全清理，请人工核对临时目录中保留的 apk-task- 文件夹"),
    "failed": ("rule check failed or returned invalid output", "规则检查失败或返回格式无效"),
}


def guarded_notice(say):
    print(say("Guarded · once loaded, matching prefixes block even with Auto-review. No one-time exception, including temp deletes.",
              "禁止预设 · 加载后命中即拦截，自动审核也不例外。临时文件删除也可能被拦截，没有单次放行选项。"))
    print(say("Commits and dependency installs inherit existing rules. This preset does not switch approval modes.",
              "提交和依赖安装沿用已有规则。本预设不切换审批模式。"))


def sample_label(command):
    return "Bash · cat > README.md" if command == core.SHELL_WRITE else " ".join(command)


def display_width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def review_table(rows, proposal, say):
    labels = {
        "user_review": say("human", "本人"), "auto_review": "AI",
        "outside_sandbox": say("outside", "沙箱外"), "platform": say("platform", "平台"),
        "blocked": say("block", "拦截"), "unknown": "?",
    }
    risks = {"without": say("Without", "移除模拟"), "guarded": say("Guarded", "禁止预设")}
    header = say("  Sample                      Current     Without     ", "  样例                        现有        移除模拟    ")
    if proposal:
        header += say("Guarded     ", "禁止预设    ")
    print(header + say("Ask / Auto*       Current layers", "手动 / 自动*      原有限制来源"))
    for row in rows:
        pair = " / ".join(labels[k] for k in review.routes(row.before))
        width = display_width(pair)
        option = f"{row.after:<12}" if proposal else ""
        layers = " + ".join(row.restricting) or ("?" if row.before in ("Unknown", "prompt", "forbidden") else "—")
        print(f"  {sample_label(row.command):<28}{row.before:<12}{row.without:<12}{option}{pair}{' '*(18-width)}{layers}")
        exposed = review.exposes_allow(row)
        if exposed:
            print("    " + " / ".join(risks[name] for name in exposed),
                  say("· existing allow would resurface and may run outside the sandbox.",
                      "· 已有 allow 将重新生效，命令可能在沙箱外运行。"))


def show_diagnosis(report, say, *, expandable=True, html=None, guarded=False):
    scope, view = report.scope, report.views[-1]
    groups = review.diagnose(view.rows)
    layers = {"user": say("user", "用户级"), "workspace": say("workspace", "工作区"),
              "project": say("project", "项目级")}
    decisions = {"prompt": say("ask", "询问"), "forbidden": say("blocked", "禁止"),
                 "allow": say("explicitly allowed", "明确允许"), "unmatched": say("no rule match", "无规则拦截")}
    sep = say(", ", "、")

    def sources(names):
        return sep.join(layers[name] for name in names) or "Unknown"

    def grouped(rows, prefix=""):
        for key, label in decisions.items():
            commands = [sample_label(row.command) for row in rows if row.before == key]
            if commands:
                print(f"  {prefix}{label} · " + sep.join(commands))
        if not rows:
            print("  —")

    print(say("Rules checked ·", "检查范围 ·"), sources(view.layers))
    if scope.project:
        print(say("Project", "当前项目"), scope.project)
    level = layers[scope.kind]
    if report.present:
        print(say(f"Kit rules found · {level} · {scope.rules.name}. The comparison leaves out only this file.",
                  f"已检测到本工具规则 · {level} · {scope.rules.name}（对比时只去掉这份文件）。"))
    elif report.present is False:
        print(say(f"No kit rules found at the {level} level. Showing current rules. "
                  "Choose 1 on the home screen to preview setup.",
                  f"{level}未检测到本工具规则，以下为当前已有规则现状（想看安装后变化请在首页选 1 预览）。"))
    else:
        print(say(f"Unknown · Could not check for the {level} kit file.",
                  f"Unknown · 无法确认{level}是否有本工具规则。"))
    notes = []
    for layer, issue in view.errors:
        notes.append(f"Unknown · {layers.get(layer, layer)} · {say(*ISSUES[issue])}")
        print("  " + notes[-1])

    title = say("\n1  Routine work that may be interrupted", "\n1  日常操作可能被误拦")
    if report.present:
        title += say(" (now -> without kit file)", "（现在 → 去掉本工具规则后）")
    print(title)
    def current_label(row):
        label = decisions.get(row.before, "Unknown")
        if row.before in ("prompt", "forbidden"):
            label += say(" ({})", "（{}）").format(sources(row.restricting))
        return label

    statuses = [current_label(r) for r in groups.interrupted]
    width = max(map(display_width, statuses), default=0)
    for row, status in zip(groups.interrupted, statuses):
        line = f"  {sample_label(row.command):<24}  {status}"
        if report.present:
            after = decisions.get(row.without, "Unknown")
            if row.before == row.without:
                after = say("still ", "仍") + after
            line += " " * (width - display_width(status)) + say(" -> ", " → ") + after
        print(line)
    if not statuses:
        print("  —")
    print(say("\n2  Routine work with no rule blocking it", "\n2  日常操作畅通（仅命令规则）"))
    grouped(groups.clear)
    print(say("\n3  Protected deletions and pushes", "\n3  危险操作正常保留把关"))
    grouped(groups.guarded)
    if groups.unguarded:
        grouped(groups.unguarded, say("Warning · no rule protection · ", "注意 · 这些命令缺少保护 · "))
        notes.append(say("Missing protection · ", "注意 · 这些命令缺少保护 · ")
                     + sep.join(sample_label(r.command) for r in groups.unguarded))
    if groups.unknown:
        print("\nUnknown · " + sep.join(sample_label(r.command) for r in groups.unknown))
    optional = [sample_label(r.command) for r in view.rows if r.before in ("prompt", "forbidden")
                and r not in groups.interrupted and r not in groups.guarded]
    if optional:
        examples = sep.join(optional[:2]) + (say("…", "等") if len(optional) > 2 else "")
        notes.append(say(f"Also restricted ({len(optional)}) · ", f"另有 {len(optional)} 个受限样例 · ") + examples)
        hint = (say("Press 1 for the full table.", "按 1 查看完整表。") if expandable
                else say("See the table below.", "见下方完整表。"))
        print(say(f"Also restricted ({len(optional)}) · {examples} · ",
                  f"另有 {len(optional)} 个样例需询问或被禁止（{examples}），") + hint)
    exposed = dict.fromkeys(sample_label(r.command) for v in report.views for r in v.rows if review.exposes_allow(r))
    if exposed:
        notes.append(say("Warning · a change could restore permission for ", "注意 · 规则变更可能让以下命令重新获得允许 · ")
                     + sep.join(exposed))
        print(notes[-1])
    footer = say("\nStatic checks on fixed samples only. No rule match does not mean automatic approval. "
                 "Prompts also depend on the sandbox and approval mode.",
                 "\n仅按固定样例静态检查，无规则拦截不代表自动放行，实际弹窗还看沙箱与审批模式。")
    print(footer)
    if html is None:
        return
    import review_html

    columns = [say("Current", "当前")]
    if report.present:
        columns.append(say("Without kit file", "去掉本工具规则后"))
    proposal = guarded and not report.refused
    if proposal:
        columns.append(say("Guarded preset", "禁止预设"))
    elif report.refused:
        notes.append(say("Guarded comparison unavailable.", "无法对比禁止预设。"))

    def entry(row):
        cells = [(row.before, current_label(row))]
        if report.present:
            cells.append((row.without, decisions.get(row.without, "Unknown")))
        if proposal:
            cells.append((row.after, decisions.get(row.after, "Unknown")))
        return sample_label(row.command), cells

    sections = (groups.interrupted, groups.clear, groups.guarded + groups.unguarded, groups.unknown)
    state = {True: say("found", "已检测到"), False: say("not found", "未检测到"), None: "Unknown"}
    summary = sources(view.layers) + say(f" · Kit file ({level})", f" · 本工具规则（{level}）") + " · " + state[report.present]
    review_html.export(html, say=say, platform="Codex", scope=summary, columns=columns,
                       secondary_column=1 if report.present else None,
                       groups=[[entry(r) for r in rows] for rows in sections], notes=notes, footer=footer)


def show_review(report, guarded, say):
    scope = report.scope
    if scope.kind == "user":
        print(say("User scope affects all projects sharing this Codex home. Only the listed layers are simulated.",
                  "用户级影响共用此 Codex 用户目录的全部项目。这里只模拟列出的候选层。"))
    print(say("Kit file for this comparison", "本次对比的规则文件"), scope.rules)
    for name, directory in scope.layers:
        print(f"  {name:<10} {directory or 'Unknown'}")
    if report.present is False:
        print(say("No kit file in this scope. Other layers may still apply.", "此范围没有套件规则文件。其他层仍可能生效。"))
    if report.refused:
        print(say("No replacement preview. The target pair is custom, incomplete or unreadable. Keep both files.",
                  "未生成替换方案。文件含自定义内容、不完整或不可读，请保留现有文件。"))
    proposal = guarded and not report.refused
    if proposal:
        guarded_notice(say)
        if report.rules_only:
            print(say("Known rule file only. Locate its original policy before considering changes.",
                      "仅匹配已知的规则文件，未定位生成它的策略。这里只对照规则，变更前先核对原策略。"))
    print(say("Current layers reproduce the restriction independently. Counts refer to examples, never dialogs.",
              "原有限制来源仅列可独立复现的候选层。以下计数按固定样例统计，不代表弹窗数。"))
    baseline = None
    for view in report.views:
        print("\n  " + " + ".join(view.layers))
        for layer, issue in view.errors:
            print(f"  Unknown · {layer} · {say(*ISSUES[issue])}")
        if all(row.before == "Unknown" for row in view.rows):
            continue
        counts = review.summary(view.rows)
        print(say("  Current prompts", "  现有询问"), counts.current_prompts,
              say("· still prompt without file", "· 略过该文件仍需审核"), counts.retained_prompts,
              "· Unknown", counts.unknown)
        if proposal:
            print(say("  Newly blocked with Guarded", "  禁止预设新增拦截"), counts.newly_blocked)
        if counts.unmasked_allows:
            print(say("  Warning · samples exposing an earlier allow in either scenario",
                      "  注意 · 模拟中会重新暴露已有 allow 的样例"), counts.unmasked_allows)
        rows = view.rows
        if baseline is not None:
            rows = [row for row in rows if row != baseline.get(row.command)]
            print(say("  Only differences from user rules", "  仅列出与用户级规则不同的样例"), len(rows))
        if rows:
            review_table(rows, proposal, say)
        if view.layers == ("user",):
            baseline = {row.command: row for row in view.rows}
    print(say("\n* Ask / Auto uses the current column. A prompt may go to the user or AI. Only Ask targets the user.",
              "\n* 手动 / 自动按「现有」列模拟。prompt 可交给本人或 AI，要求本人审查时选「请求批准」。"))
    print(say("Platform = no matching rule. Sandbox, trust, approval policy and actual dialogs remain unverified.",
              "平台表示规则未匹配。沙箱、信任、审批策略及实际弹窗仍需核实。"))
    if report.present and any(r.before == r.without == "prompt" for v in report.views for r in v.rows):
        print(say("A prompt survives removal. Review the indicated layers first. Adding an allow cannot override it.",
                  "去掉这份文件后仍有命令需要询问。请先核对表中的来源，新增 allow 无法覆盖 prompt。"))
    if any(r.before == "prompt" and r.without != "prompt" and r.without != "Unknown"
           for v in report.views for r in v.rows) and not guarded:
        print(say("To compare a starter alternative without writing, add --guarded to this --review command.",
                  "如需只读对比另一种预设，可在本条 --review 命令后加 --guarded。"))
    if any(review.exposes_allow(r) for v in report.views for r in v.rows):
        print(say("Keep the gate until the underlying allow has been reviewed. Check the user view across projects.",
                  "建议先保留现有门槛，复核底层 allow 及跨项目影响后再决定。"))
    print(say("Prefer scoped edits and known local tests from the outset. Never bypass a prompt or denial.",
              "普通文档优先局部编辑，常规测试先确认其影响范围。不得绕过审批或拒绝。"))
    if proposal:
        if report.diffs:
            print(say("\nProposal only · no replacement will be written.", "\n仅供核对 · 不执行替换。"))
            for diff in report.diffs:
                print(diff)
        else:
            print(say("Reviewed files already match this preset.", "已核对的文件与该预设一致。"))


def show_comparison(plan, say):
    print(say("Candidate layers · only these files are simulated. Other projects can differ.",
              "候选规则层 · 只模拟以下目录内的规则，其他项目可能不同。"))
    for name, directory in plan.scope.layers:
        print(f"  {name:<10} {directory or 'Unknown'}")
    previous = None
    for view in plan.comparison.views:
        print("\n  " + " + ".join(view.layers))
        for layer, issue in view.errors:
            print(f"  Unknown · {layer} · {say(*ISSUES[issue])}")
        if previous == view.rows and not view.errors:
            print(say("  Same sample results as the user layer.", "  样例结果与上方用户层相同。"))
            continue
        previous = view.rows
        if all(row.before == row.after == "Unknown" for row in view.rows):
            continue
        print(say("  Command                         Before       After        Kit",
                  "  命令                            原有         叠加后       本次规则"))
        for row in view.rows:
            change = "*" if row.before != row.after else " "
            shell_write = row.command == core.SHELL_WRITE
            label = sample_label(row.command)
            kit = plan.decisions.get(row.command, "—")
            if row.command in core.DOCUMENT_SAMPLES:
                kit = row.kit or "Unknown"
            print(f"{change} {label:<31} {row.before:<12} {row.after:<12} {kit}")
            if shell_write and row.before in ("prompt", "forbidden"):
                sources = " + ".join(row.restricting) or "Unknown"
                print(say(f"  Existing {row.before} reproduced in · {sources}. Redirection can match Bash as a whole.",
                          f"  独立复现原有 {row.before} 的候选层 · {sources}。重定向可能按整条 Bash 脚本匹配。"))
                if row.before == row.after:
                    print(say("  This restriction remains after installation. A plain cat read can differ.",
                              "  安装后该限制仍在。普通 cat 读取可能有不同结果。"))
    print(say("* changed · forbidden > prompt > allow. Unmatched gives no permission. Unknown cannot predict a change.",
              "* 表示变化。forbidden 禁止优先于 prompt 询问，再到 allow 允许。unmatched 不授予权限，Unknown 无法判断。"))
    print(say("Command Rules · sample prefixes only. Trust and actual loading remain unverified.",
              "Command Rules 命令规则 · 只比对示例前缀，项目是否受信任、规则是否加载仍需验证。"))
    print(say("Sandbox · file and network boundaries stay unchanged.",
              "Sandbox 沙箱 · 不改文件读写范围或联网限制。"))
    print(say("Approval Mode · unchanged. Ask for approval can show a native prompt. Auto-review can decide silently.",
              "Approval Mode 审批模式 · 保持原样。请求批准可能弹出原生审批，自动审核可能直接裁决。"))


def show_diff(plan, choices, extra, say):
    print(say("\n4/5  Review both changes", "\n4/5  核对两份完整差异"))
    labels = {"ask": say("Ask", "询问"), "deny": say("Deny", "禁止"), "inherit": say("Inherit", "沿用")}
    for key, action in choices.items():
        print(f"  {labels[action]:<8} {say(*OPTIONS[key])}")
    for tokens, action in extra.items():
        print(f"  {labels[action]:<8} {' '.join(tokens)}")
    print(say("Prefixes include longer commands. Deletion rules also match temp files.",
              "命令前缀也覆盖后续带参数的命令，删除规则也匹配临时文件。"))
    print(say("Messages, payments and disclosures require separate instructions. No AGENTS.md or logging changes.",
              "外发、付款及任务结束汇报需另行启用行为规则。这里不改 AGENTS.md 或日志设置。"))
    print(say("Network policy · unrestricted for a future profile. This wizard installs command rules only.",
              "网络策略 · unrestricted 仅用于后续生成的配置档。此向导只安装命令规则。"))
    for item in plan.files:
        print(f"\n{item.target}")
        print(item.diff or say("  Unchanged.", "  已一致。"))
    print(say("Keep both personal files out of Git.", "两个个人文件请勿提交到 Git。"))


def clear_pending_input():
    """Do not consume a previous paste or type-ahead as an owner decision."""
    sys.stdout.flush()
    if sys.platform == "win32":
        import msvcrt
        while msvcrt.kbhit():
            msvcrt.getwch()
    else:
        import termios
        try:
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except (termios.error, ValueError) as exc:
            raise C.Failure(["Cannot prepare a fresh terminal confirmation."]) from exc


def approve(plan, say):
    saved = False
    for index, (item, word) in enumerate(zip(plan.files, ("SAVE", "INSTALL"))):
        if item.old == item.new:
            continue
        print(say("Owner only · review the diff and confirm this path", "仅本人操作 · 请核对上方差异并确认路径"))
        print(f"  {plan.scope.kind} · {item.target}")
        if not saved:
            print(say("BACK to start over.", "输入 BACK 返回第一步。"))
        while True:
            clear_pending_input()
            answer = input(say(f"Type {word} to create this file, Enter to stop > ",
                               f"输入 {word} 创建此文件，直接回车停止 > "))
            if answer == word or answer.strip().upper() != word:
                break
            print(say(f"No confirmation yet. Type exactly {word} in uppercase or press Enter to stop.",
                      f"还没确认此文件。请准确输入大写 {word}，或直接回车停止。"))
        if not saved and answer == "BACK":
            return "back"
        if answer != word:
            if saved:
                print(say("Stopped. Previously saved files remain.", "已停止，已保存的文件会保留。"))
            else:
                print(say("Stopped. No files were written.", "已停止，未写入任何文件。"))
            return "stop"
        core.create_approved(plan, index)
        saved = True
        print(say("Saved and read back", "已保存并回读核实"), item.name)
    return "done"


def show_status(status, say):
    print(f"  {say('Generated', '已生成 Generated')} {status.generated}   "
          f"{say('Installed', '已写入 Installed')} {status.installed}")
    print(f"  {say('Verified', '已验证生效 Verified')} {status.verified}   "
          f"{say('Unknown', '生效未知 Unknown')} {status.unknown}")
    if status.verified:
        print(say("Owner observed only the probe in this session. The source layer is unknown.",
                  "本人仅在本次会话核实了验证命令的行为。无法据此判定来源层。"))


def finish(scope, decisions, say, verify_live=False, status=None):
    print(say("\n5/5  Command rule status", "\n5/5  命令规则状态"))
    checked = status is None
    if checked:
        print(say("Disk verified. Rules match the current policy's command output only.",
                  "磁盘校验通过。命令规则与当前策略的生成结果一致。"))
        status = core.Status.on_disk(decisions)
    if core.PROBE in decisions:
        print(say("After installation restart Codex. In a fresh trusted project session use Ask for approval.",
                  "安装后重启 Codex，在受信任项目的新会话选择「请求批准」。"))
        print(say("Request two separate default shell calls. Do not combine them or request elevation.",
                  "请分两次独立调用默认终端工具。不要合并或主动提权。"))
        print("  echo APK_CONTROL\n  echo APK_ASK")
        if verify_live:
            print(say("Only count native decisions. Chat, auto-review, missing calls or doubt = Unknown.",
                      "只认原生审批或拦截。聊天提问、自动审核、未调用或不确定均记为 Unknown。"))
            fresh = input(say("Fresh session as above? Type YES if so > ",
                              "是否按上面要求在新会话验证？确认请输入 YES > ")) == "YES"
            direct = fresh and input(say("CONTROL ran without a prompt? Type YES if so > ",
                                         "CONTROL 直接执行且未弹窗？确认请输入 YES > ")) == "YES"
            probe = None
            if direct:
                answer = input(say("ASK result · 1 native prompt  2 native block  Enter unknown > ",
                                   "ASK 结果 · 1 原生审批  2 原生拦截  回车未知 > "))
                probe = {"1": "native_prompt", "2": "native_block"}.get(answer)
            if core.verify(scope) != decisions:
                raise C.Failure(["Rules changed during verification."])
            status = core.runtime_status(decisions, fresh=fresh, control="direct" if direct else None, probe=probe)
    else:
        print(say("No probe in this policy. Live enforcement remains unknown.",
                  "本策略不含验证命令，实际生效情况未知。"))
    show_status(status, say)
    if checked and not verify_live:
        print(say("Keep the project and scope. Replace preset and --apply flags with --check for disk only.",
                  "保留项目与范围，去掉预设和 --apply 参数，使用 --check 核对磁盘。"), f"--scope {scope.kind}")
        if core.PROBE in decisions:
            print(say("For a read-only review of the two observations, use --verify instead of --check.",
                      "核对两次观察结果时，把 --check 换成 --verify。仅本次显示，不保存。"))
    print(say("Approval sources and event delivery require separate evidence.",
              "审批来源和日志投递需另行核实。"))


def wants_review(args, say):
    if args.review:
        return True
    if args.apply or args.check or args.verify or args.draft_stdin or args.pilot or args.defaults or args.guarded:
        return False
    return menu(say("What would you like to do?", "你想做什么？"), {
        "1": ("First-time setup", "首次安装与配置"),
        "2": ("Review existing rules (why do I keep getting prompts?)", "体检已有规则（看看为什么老弹窗）"),
    }, "1", say) == "2"


def run_review(args, say):
    scope = core.resolve_scope(args.scope or "project", args.project, args.workspace)
    print(say("Read-only review · checking command rules without running samples.",
              "只读体检 · 正在检查命令规则，不执行样例。"), flush=True)
    report = review.inspect(scope, guarded=args.guarded, prefer_installed=args.scope is None)
    # Explicit preset comparisons and scripted reviews always include the details.
    expandable = args.html is None and not args.guarded and (not args.review or (sys.stdin.isatty() and sys.stdout.isatty()))
    show_diagnosis(report, say, expandable=expandable, html=args.html, guarded=args.guarded)
    if expandable:
        try:
            answer = input(say("1 to expand the full comparison, Enter to finish > ",
                               "输入 1 展开完整对比表，回车结束 > "))
        except EOFError:
            return
        if answer.strip() != "1":
            return
    show_review(report, args.guarded, say)


def main(argv=None):
    C.cli_output()
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--scope", choices=("project", "user"), help="choose which kit file to install or compare")
    parser.add_argument("--project", help="Git project for installation or user-scope comparison")
    parser.add_argument("--workspace", help="enclosing workspace to include in the comparison")
    parser.add_argument("--lang", choices=("en", "zh"), default="en", help="English or 简体中文")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--defaults", action="store_true", help="basic deletion and push prompts")
    mode.add_argument("--pilot", action="store_true", help="also ask for commit, npm/pip installs and echo APK_ASK")
    mode.add_argument("--guarded", action="store_true", help="block deletion prefixes and Git push, inherit commits and installs")
    parser.add_argument("--review", action="store_true", help="read-only layer review, optionally compare --guarded")
    parser.add_argument("--html", metavar="FILE", help="export --review to a new offline .html file")
    mode.add_argument("--draft-stdin", action="store_true", help="preview only, read one JSON draft on stdin")
    mode.add_argument("--check", action="store_true", help="compare policy and rules on disk only")
    mode.add_argument("--verify", action="store_true", help="check disk and review owner observations, read only")
    parser.add_argument("--apply", action="store_true", help="owner only, separate interactive file approvals")
    args = parser.parse_args(argv)
    if args.html is not None and not args.review:
        parser.error("--html requires --review")
    if args.review and (args.apply or args.check or args.verify or args.draft_stdin or args.pilot or args.defaults):
        parser.error("--review is read-only and supports only --guarded, scope, paths and language")
    if args.apply and (args.check or args.verify):
        parser.error("--check and --verify cannot be combined with --apply")
    if args.draft_stdin:
        if args.apply or not args.scope:
            parser.error("--draft-stdin requires --scope and cannot be combined with --apply")
        if (args.scope == "project" or args.workspace) and not args.project:
            parser.error("Specify the target Git repository with --project")

    def say(en, zh):
        return zh if args.lang == "zh" else en

    if args.project is not None:
        args.project = os.path.expanduser(args.project)
        if not os.path.isdir(args.project):
            print(say("Project directory not found or inaccessible. Check --project and try again.",
                      "项目目录不存在或无法访问。请检查 --project 路径后重试。"), file=sys.stderr)
            return 1
    try:
        if wants_review(args, say):
            run_review(args, say)
            return 0
        if (args.apply or args.verify) and not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise C.Failure([say("Run --apply or --verify directly in a terminal.",
                                 "请由本人在终端直接运行 --apply 或 --verify。")])
        while True:
            scope = select_scope(args, say)
            if args.check or args.verify:
                finish(scope, core.verify(scope), say, args.verify)
                return 0
            choices, extra = select_rules(args, say)
            if choices == core.GUARDED and not extra:
                guarded_notice(say)
            print(say("\n3/5  Before and after · checking rule samples only",
                      "\n3/5  安装前后对比 · 仅读取规则并检查样例"), flush=True)
            plan = core.preview(scope, choices, extra)
            show_comparison(plan, say)
            show_diff(plan, choices, extra, say)
            if args.draft_stdin:
                print(say("Review ID (never approval)", "复核标识（不代表批准）"), plan.review_id)
                print(say("Exact rules directory", "规则目标目录"), scope.rules.parent)
            if plan.complete:
                finish(scope, core.verify(scope, plan), say)
            elif not args.apply:
                if args.draft_stdin:
                    print(say("Preview only. Show both diffs and get the owner's direct approval per file.",
                              "仅预览。请向本人展示完整差异，每个文件须分别获得本人直接批准。"))
                else:
                    print(say("Preview only. No changes. Repeat with --apply to review and confirm.",
                              "仅预览，本次未改动。本人可加 --apply 重新审阅并逐项确认。"))
                finish(scope, plan.decisions, say, status=plan.status)
            else:
                result = approve(plan, say)
                if result == "back":
                    args.scope, args.pilot, args.defaults, args.guarded = None, False, False, False
                    continue
                if result == "stop":
                    return 1
                finish(scope, core.verify(scope, plan), say)
            return 0
    except (C.Failure, OSError, EOFError, KeyboardInterrupt) as exc:
        detail = str(exc) if isinstance(exc, C.Failure) else type(exc).__name__
        print(say("Stopped", "已停止"), detail, file=sys.stderr)
        if args.apply:
            print(say("Check both paths. Prior writes are retained.", "请核对两个文件，已完成的写入会保留。"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
