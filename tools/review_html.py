"""Single-file report for fixed permission samples. No raw rule, path or terminal output input."""

from html import escape
import os
from pathlib import Path

import _common as C


CSS = """
*{box-sizing:border-box}
body{margin:0;background:#f3f6f8;color:#192937;font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:auto;padding:36px 24px;overflow-wrap:anywhere}
header,h2{display:flex;align-items:center;gap:12px}
header{font-weight:700;border-bottom:1px solid #d6dfe4;padding-bottom:18px}
header i{background:#163549;color:#87e4cd;border-radius:8px;width:32px;text-align:center;font:700 21px/32px monospace}
small{margin-left:auto;color:#516577;font-size:13px;font-weight:500}
h1{font-size:clamp(25px,4vw,34px);letter-spacing:-.035em;margin:24px 0 4px}
p,footer{color:#475d6c;margin:0 0 20px}
aside{background:#fff7df;border-left:4px solid #d59726;padding:11px 16px;color:#734706;font-size:14px}
aside+aside{padding-top:0}
section{background:white;border:1px solid #dce4e9;border-radius:14px;margin:18px 0;overflow:hidden}
h2{padding:16px 20px;margin:0;font-size:17px;line-height:1.35}
h2 b{font:700 13px/28px ui-monospace,monospace;text-align:center;min-width:32px;border-radius:7px}
h2 small{white-space:nowrap}
table{width:100%;border-collapse:collapse;table-layout:fixed;text-align:left}
th,td{border-top:1px solid #e7edf0;padding:10px 20px;overflow-wrap:anywhere}
thead th{color:#536877;background:#f8fafb;font-size:13px;font-weight:600;padding-block:7px}
th[scope=row]{font:600 14px/1.5 ui-monospace,monospace}
td span{display:inline-block;padding:3px 9px;font-size:13px;font-weight:600;border-radius:6px}
.good{background:#e0f7ee;color:#086346}
.warn{background:#fff1cb;color:#824803}
.risk{background:#ffe6e4;color:#a42629}
.neutral{background:#eff3f6;color:#506174;font-weight:500}
.empty{padding:0 20px;font-size:14px}
footer{font-size:13px;margin-top:24px}
@media(max-width:660px){
 main{padding:20px 12px} h2{padding:14px;font-size:16px}
 table,tbody,tr,th[scope=row]{display:block}
 thead{display:none} th[scope=row]{padding:12px 14px 4px}
 td{display:flex;justify-content:space-between;align-items:center;gap:8px;border:0;padding:4px 14px}
 td span{min-width:0}td:before{content:attr(data-label);color:#536877;font-size:12px;flex-shrink:0;max-width:42%}
 td:last-child{padding-bottom:12px}
}
@media print{body{background:white}main{padding:0}h2{break-after:avoid}tr{break-inside:avoid}}
"""


def tone(key, dangerous):
    if key is None:  # No corresponding sample on this platform.
        return "neutral"
    if key in ("allow", "unmatched"):
        return "risk" if dangerous else "good"
    if key in ("deny", "forbidden"):
        return "good" if dangerous else "risk"
    if dangerous and key in ("ask", "prompt"):
        return "good"
    return "warn"


def render(*, say, platform, scope, columns, groups, notes, footer, secondary_column=None):
    """A secondary comparison column shows outcomes without contributing alerts or badge colors."""
    lang = say("en", "zh-CN")
    title = escape(platform + say(" permission review", " 权限规则体检"))
    headings = (
        say("Routine work that may be interrupted", "日常操作可能被误拦"),
        say("Routine work clear of rule restrictions", "日常操作畅通（仅命令或工具规则）"),
        say("Deletion and push protection", "危险操作把关情况"),
        say("Unknown · Review manually", "Unknown · 这些操作需要人工核对"),
    )
    html = [f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>{CSS}</style></head><body><main>
<header><i aria-hidden="true">✓</i>Agent Permission Kit<small>{say("Offline report", "离线报告")}</small></header>
<h1>{title}</h1><p>{escape(scope)}</p>"""]
    html.extend(f"<aside>{escape(note)}</aside>" for note in notes)
    for index, (heading, rows) in enumerate(zip(headings, groups, strict=True), 1):
        if index == 4 and not rows:
            continue
        count = str(len(rows)) + say(" sample" if len(rows) == 1 else " samples", " 个样例")
        colors = {tone(key, index == 3) for _, cells in rows
                  for pos, (key, _) in enumerate(cells) if pos != secondary_column}
        color = "risk" if "risk" in colors else "warn" if "warn" in colors or not rows else "good"
        html.append(f'<section><h2><b class="{color}">{index:02}</b>{escape(heading)}<small>{count}</small></h2>')
        if not rows:
            html.append(f'<p class="empty">{say("No samples in this group", "本组没有样例")}</p></section>')
            continue
        html.append("<table><thead><tr>")
        for label in (say("Sample", "操作样例"), *columns):
            html.append(f'<th scope="col">{escape(label)}</th>')
        html.append("</tr></thead><tbody>")
        for name, cells in rows:
            html.append(f'<tr><th scope="row">{escape(name)}</th>')
            for pos, (column, (key, text)) in enumerate(zip(columns, cells, strict=True)):
                status = "neutral" if pos == secondary_column else tone(key, index == 3)
                if index == 3 and status == "risk":
                    text = say("No protection · ", "缺少保护 · ") + text
                html.append(f'<td data-label="{escape(column)}"><span class="{status}">{escape(text)}</span></td>')
            html.append("</tr>")
        html.append("</tbody></table></section>")
    html.append(f"<footer>{escape(footer.strip())}</footer></main></body></html>")
    return "\n".join(html) + "\n"


def export(path, *, say, announce=True, protected_dirs=(), **data):
    """Publish once in an existing directory, then verify the exact bytes."""
    protected = {".git", ".codex", ".claude", ".codex.json", ".claude.json", ".credentials.json", "auth.json"}
    protected.update(protected_dirs)
    try:
        target = Path(C.clean_path(os.fspath(path)))
        if target.suffix.lower() != ".html" or not os.fspath(path).lower().endswith(".html"):
            raise ValueError
        if any(p.casefold().rstrip(" .") in protected for p in target.parts):
            raise ValueError
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
            root = os.environ.get(key)
            if not root:
                continue
            config = os.path.abspath(os.path.expanduser(root)).casefold()
            if Path(str(target).casefold()).is_relative_to(config):
                raise ValueError
        if C.check_chain(target.parent) is not None:
            raise ValueError
        try:
            target.lstat()
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError
    except (OSError, ValueError, C.Failure):
        raise C.Failure([say("Choose a new .html file in an existing non-config directory without links.",
                             "请选择已有普通目录下的新 .html 文件，避开配置目录和链接。")]) from None

    body = render(say=say, **data).encode("utf-8")
    try:
        C.install(target.parent, target, body, None, None, None, "report", new_mode=0o600, create_only=True)
        if C.check_chain(target.parent) is not None or C.readback(target) != body:
            raise ValueError
    except (C.Failure, ValueError, OSError):
        raise C.Failure([say("Could not create or verify the HTML report. Check the destination.",
                             "无法创建或核对 HTML 报告，请检查目标文件。")]) from None
    if announce:
        print(say("Offline HTML report saved and verified.", "已导出并核对离线 HTML 报告。"))
