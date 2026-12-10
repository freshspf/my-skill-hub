#!/usr/bin/env python3
"""将 code-study-doc 生成的精排 Markdown 一键渲染为美观、零依赖的单文件离线 HTML。

用法:
    python3 render_html.py <input.md> [-o <output.html>] [--title <标题>]
"""

from __future__ import annotations

import argparse
import hashlib
import html
import re
import sys
from pathlib import Path


CALLOUT_META = {
    "NOTE": ("说明", "callout-note"),
    "TIP": ("要点", "callout-tip"),
    "IMPORTANT": ("重点", "callout-important"),
    "WARNING": ("注意", "callout-warning"),
    "CAUTION": ("警示", "callout-caution"),
}


def slugify(text: str, used: dict[str, int]) -> str:
    clean = re.sub(r"<[^>]+>", "", text).strip().lower()
    base = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", clean).strip("-") or "section"
    count = used.get(base, 0)
    used[base] = count + 1
    return base if count == 0 else f"{base}-{count}"


def render_inline(text: str) -> str:
    """渲染行内 Markdown 语法，先保护行内代码再转义 HTML。"""
    code_tokens: list[str] = []

    def stash_code(match: re.Match[str]) -> str:
        code_tokens.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00CODE{len(code_tokens) - 1}\x00"

    text = re.sub(r"`([^`]+)`", stash_code, text)
    text = html.escape(text, quote=False)

    # 图片 ![alt](url)
    text = re.sub(
        r"!\[([^\]]*)\]\(([^)\s]+)\)",
        lambda m: f'<img src="{html.escape(m.group(2), quote=True)}" alt="{html.escape(m.group(1), quote=True)}" loading="lazy">',
        text,
    )
    # 链接 [label](url)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)\s]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        text,
    )
    # 粗体 / 斜体 / 删除线
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"~~(.+?)~~", r"<del>\1</del>", text)

    for idx, token in enumerate(code_tokens):
        text = text.replace(f"\x00CODE{idx}\x00", token)
    return text


def is_table_separator(line: str) -> bool:
    stripped = line.strip().strip("|")
    if not stripped:
        return False
    cells = [c.strip() for c in stripped.split("|")]
    return all(bool(re.fullmatch(r":?-{3,}:?", c)) for c in cells)


def split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def parse_blocks(lines: list[str], toc: list[dict[str, str | int]], used_slugs: dict[str, int]) -> str:
    """将 Markdown 行列表解析为结构化 HTML。"""
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 空行
        if not stripped:
            i += 1
            continue

        # 围栏代码块 ```lang
        fence_match = re.match(r"^(`{3,}|~{3,})\s*([^\s]*)\s*$", stripped)
        if fence_match:
            fence_char = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
            lang = fence_match.group(2).strip()
            i += 1
            code_lines: list[str] = []
            while i < n:
                end_line = lines[i].strip()
                if end_line.startswith(fence_char * fence_len) and len(set(end_line)) == 1:
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            raw_code = "\n".join(code_lines)
            escaped = html.escape(raw_code)
            lang_label = html.escape(lang) if lang else "text"
            extra_class = " is-mermaid" if lang.lower() == "mermaid" else ""
            mermaid_hint = (
                '<span class="code-badge">Mermaid 图源码 · 可在 IDE / Obsidian 中直接渲染</span>'
                if lang.lower() == "mermaid"
                else f'<span class="code-lang">{lang_label}</span>'
            )
            out.append(
                f'<div class="code-wrap{extra_class}">'
                f'<div class="code-head">{mermaid_hint}'
                f'<button class="copy-btn" type="button" data-copy>复制</button></div>'
                f'<pre><code class="lang-{html.escape(lang.lower() or "text")}">{escaped}</code></pre>'
                f"</div>"
            )
            continue

        # 原生 <details> 折叠块（内部继续解析 Markdown）
        if stripped.lower().startswith("<details"):
            open_tag = stripped
            i += 1
            inner_lines: list[str] = []
            depth = 1
            while i < n and depth > 0:
                cur = lines[i].strip().lower()
                if cur.startswith("<details"):
                    depth += 1
                elif cur.startswith("</details>"):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                inner_lines.append(lines[i])
                i += 1

            summary_html = "展开详情"
            body_lines: list[str] = []
            found_summary = False
            for idx_in, in_line in enumerate(inner_lines):
                sum_m = re.match(r"^\s*<summary>(.*?)</summary>\s*$", in_line, flags=re.IGNORECASE)
                if sum_m and not found_summary:
                    summary_html = render_inline(sum_m.group(1).strip())
                    found_summary = True
                else:
                    body_lines.append(in_line)

            inner_html = parse_blocks(body_lines, toc, used_slugs)
            is_open = " open" if re.search(r"\bopen\b", open_tag, flags=re.IGNORECASE) else ""
            out.append(
                f"<details class=\"fold\"{is_open}>"
                f"<summary>{summary_html}</summary>"
                f"<div class=\"fold-body\">{inner_html}</div>"
                f"</details>"
            )
            continue

        # 水平分隔线
        if re.fullmatch(r"(?:-{3,}|\*{3,}|_{3,})", stripped):
            out.append("<hr>")
            i += 1
            continue

        # 标题
        heading_match = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            raw_title = heading_match.group(2).strip()
            rendered_title = render_inline(raw_title)
            plain_title = re.sub(r"<[^>]+>", "", rendered_title)
            sid = slugify(plain_title, used_slugs)
            if level in (2, 3):
                toc.append({"level": level, "id": sid, "title": plain_title})
            if level == 2:
                out.append(
                    f'<div class="sec-head" data-sec="{sid}">'
                    f'<h2 id="{sid}">{rendered_title}</h2>'
                    f'<button class="done-btn" type="button" data-done="{sid}" aria-pressed="false">标记已理解</button>'
                    f"</div>"
                )
            else:
                out.append(f'<h{level} id="{sid}">{rendered_title}</h{level}>')
            i += 1
            continue

        # 引用块 / Callout
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q = lines[i].strip()[1:]
                quote_lines.append(q[1:] if q.startswith(" ") else q)
                i += 1
            first_q = quote_lines[0].strip() if quote_lines else ""
            callout_m = re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", first_q, flags=re.IGNORECASE)
            if callout_m:
                kind = callout_m.group(1).upper()
                label, css_cls = CALLOUT_META[kind]
                rest_first = callout_m.group(2).strip()
                body_q = ([rest_first] if rest_first else []) + quote_lines[1:]
                inner_q = parse_blocks(body_q, toc, used_slugs)
                out.append(
                    f'<aside class="callout {css_cls}">'
                    f'<div class="callout-title">{label}</div>'
                    f'<div class="callout-body">{inner_q}</div>'
                    f"</aside>"
                )
            else:
                inner_q = parse_blocks(quote_lines, toc, used_slugs)
                out.append(f"<blockquote>{inner_q}</blockquote>")
            continue

        # 表格
        if "|" in line and i + 1 < n and is_table_separator(lines[i + 1]):
            headers = split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(split_table_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{render_inline(h)}</th>" for h in headers)
            tbody_rows = []
            for r in rows:
                padded = r + [""] * max(0, len(headers) - len(r))
                tds = "".join(f"<td>{render_inline(c)}</td>" for c in padded[: len(headers)])
                tbody_rows.append(f"<tr>{tds}</tr>")
            out.append(
                '<div class="table-wrap"><table>'
                f"<thead><tr>{thead}</tr></thead>"
                f"<tbody>{''.join(tbody_rows)}</tbody>"
                "</table></div>"
            )
            continue

        # 无序列表 / 任务列表
        if re.match(r"^[-*+]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+", lines[i]):
                item_text = re.sub(r"^\s*[-*+]\s+", "", lines[i]).strip()
                task_m = re.match(r"^\[([ xX])\]\s+(.*)$", item_text)
                if task_m:
                    checked = "checked" if task_m.group(1).lower() == "x" else ""
                    items.append(
                        f'<li class="task-item"><input type="checkbox" disabled {checked}> '
                        f"<span>{render_inline(task_m.group(2))}</span></li>"
                    )
                else:
                    items.append(f"<li>{render_inline(item_text)}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        # 有序列表
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_text = re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip()
                items.append(f"<li>{render_inline(item_text)}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # 普通段落（合并连续非特殊行）
        para_lines: list[str] = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith("#")
                or nxt.startswith(">")
                or nxt.startswith("```")
                or nxt.startswith("~~~")
                or nxt.lower().startswith("<details")
                or re.match(r"^[-*+]\s+", nxt)
                or re.match(r"^\d+\.\s+", nxt)
                or re.fullmatch(r"(?:-{3,}|\*{3,}|_{3,})", nxt)
                or ("|" in lines[i] and i + 1 < n and is_table_separator(lines[i + 1]))
            ):
                break
            para_lines.append(nxt)
            i += 1
        out.append(f"<p>{render_inline(' '.join(para_lines))}</p>")

    return "\n".join(out)


def extract_doc_title(lines: list[str], fallback: str) -> str:
    for line in lines:
        m = re.match(r"^#\s+(.+?)\s*#*$", line.strip())
        if m:
            return m.group(1).strip()
    return fallback


HTML_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<style>
:root {{
  --bg: #f6f7f9;
  --surface: #ffffff;
  --ink: #222732;
  --muted: #606a7a;
  --line: #e6e9ef;
  --accent: #2f62d6;
  --accent-soft: #edf3ff;
  --code-bg: #1e2430;
  --code-ink: #dfe6f3;
  --inline-code-bg: #f1f3f7;
  --inline-code-ink: #b83254;
  --tip-bg: #eff7f1; --tip-bd: #5aa372; --tip-fg: #245b38;
  --note-bg: #eff4ff; --note-bd: #5a83e0; --note-fg: #25468f;
  --imp-bg: #f5f0ff; --imp-bd: #8a63d2; --imp-fg: #4b2d87;
  --warn-bg: #fff8eb; --warn-bd: #d99326; --warn-fg: #7a4f0c;
  --caut-bg: #fff1f0; --caut-bd: #d6554e; --caut-fg: #87231e;
  --sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --mono: "SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace;
}}
[data-theme="dark"] {{
  --bg: #13161c;
  --surface: #1a1f29;
  --ink: #e4e8f0;
  --muted: #98a2b3;
  --line: #2a3140;
  --accent: #7aa2ff;
  --accent-soft: #1f2b47;
  --code-bg: #0f131a;
  --code-ink: #d8e1f0;
  --inline-code-bg: #252c3a;
  --inline-code-ink: #ff8fa8;
  --tip-bg: #16281d; --tip-bd: #3d8b59; --tip-fg: #9ce0b4;
  --note-bg: #17233b; --note-bd: #4e78d6; --note-fg: #a7c3ff;
  --imp-bg: #231a36; --imp-bd: #7f59c9; --imp-fg: #cbb5ff;
  --warn-bg: #2c2314; --warn-bd: #c28522; --warn-fg: #f5cd7e;
  --caut-bg: #2e1918; --caut-bd: #c74f48; --caut-fg: #f7a6a1;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; scroll-padding-top: 24px; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font: 15.5px/1.85 var(--sans);
  -webkit-font-smoothing: antialiased;
}}
.layout {{
  display: grid;
  grid-template-columns: 268px minmax(0, 1fr);
  max-width: 1220px;
  margin: 0 auto;
  min-height: 100vh;
}}
.sidebar {{
  position: sticky;
  top: 0;
  height: 100vh;
  overflow-y: auto;
  padding: 28px 20px 32px;
  border-right: 1px solid var(--line);
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 18px;
}}
.side-top {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}}
.brand {{
  font-size: 13px;
  font-weight: 600;
  color: var(--accent);
  letter-spacing: 0.02em;
}}
.icon-btn {{
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--muted);
  border-radius: 6px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}}
.icon-btn:hover {{ color: var(--ink); border-color: var(--accent); }}
.progress-box {{
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
}}
.progress-meta {{
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 6px;
}}
.progress-bar {{
  height: 5px;
  background: var(--line);
  border-radius: 99px;
  overflow: hidden;
}}
.progress-fill {{
  height: 100%;
  width: 0%;
  background: var(--accent);
  transition: width 0.2s ease;
}}
.toc {{
  display: flex;
  flex-direction: column;
  gap: 3px;
}}
.toc a {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  text-decoration: none;
  color: var(--muted);
  font-size: 13.5px;
  line-height: 1.5;
  padding: 6px 10px;
  border-radius: 6px;
  transition: background 0.15s, color 0.15s;
}}
.toc a.lvl-3 {{
  padding-left: 22px;
  font-size: 12.5px;
}}
.toc a:hover {{ background: var(--bg); color: var(--ink); }}
.toc a.active {{
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}}
.toc-check {{
  font-size: 12px;
  color: var(--tip-bd);
  flex-shrink: 0;
}}
.mobile-bar {{
  display: none;
  position: sticky;
  top: 0;
  z-index: 20;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  padding: 10px 16px;
  align-items: center;
  justify-content: space-between;
}}
.content-wrap {{
  padding: 36px 40px 80px;
  min-width: 0;
}}
article.doc {{
  max-width: 820px;
  margin: 0 auto;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 40px 46px 52px;
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.03);
}}
.doc h1 {{
  font-size: 28px;
  line-height: 1.4;
  margin: 0 0 18px;
  letter-spacing: -0.02em;
}}
.sec-head {{
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin: 34px 0 14px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--line);
}}
.sec-head h2 {{
  margin: 0;
  font-size: 20px;
  line-height: 1.45;
}}
.done-btn {{
  flex-shrink: 0;
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 99px;
  border: 1px solid var(--line);
  background: var(--bg);
  color: var(--muted);
  cursor: pointer;
  transition: all 0.15s;
}}
.done-btn:hover {{ border-color: var(--accent); color: var(--accent); }}
.done-btn[aria-pressed="true"] {{
  background: var(--tip-bg);
  border-color: var(--tip-bd);
  color: var(--tip-fg);
  font-weight: 500;
}}
.doc h3 {{ font-size: 17px; margin: 24px 0 10px; line-height: 1.5; }}
.doc h4 {{ font-size: 15.5px; margin: 18px 0 8px; color: var(--muted); }}
.doc p {{ margin: 0 0 14px; }}
.doc ul, .doc ol {{ margin: 0 0 16px; padding-left: 22px; }}
.doc li {{ margin: 5px 0; }}
.doc li.task-item {{ list-style: none; margin-left: -18px; }}
.doc a {{ color: var(--accent); text-decoration: none; }}
.doc a:hover {{ text-decoration: underline; }}
.doc hr {{ border: 0; border-top: 1px solid var(--line); margin: 28px 0; }}
.doc code {{
  font-family: var(--mono);
  font-size: 0.87em;
  background: var(--inline-code-bg);
  color: var(--inline-code-ink);
  padding: 2px 6px;
  border-radius: 5px;
  overflow-wrap: anywhere;
}}
.code-wrap {{
  margin: 16px 0 20px;
  border-radius: 10px;
  overflow: hidden;
  background: var(--code-bg);
  border: 1px solid var(--line);
}}
.code-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 14px;
  background: rgba(255, 255, 255, 0.04);
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  font-size: 12px;
  color: #9ba7bc;
}}
.code-badge {{ color: #8fb4ff; }}
.copy-btn {{
  background: transparent;
  color: #b7c2d6;
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 5px;
  padding: 2px 9px;
  font-size: 11.5px;
  cursor: pointer;
}}
.copy-btn:hover {{ color: #fff; border-color: rgba(255, 255, 255, 0.4); }}
.code-wrap pre {{
  margin: 0;
  padding: 15px 18px;
  overflow-x: auto;
  font: 13.5px/1.7 var(--mono);
  color: var(--code-ink);
}}
.code-wrap pre code {{
  background: none;
  color: inherit;
  padding: 0;
  font-size: inherit;
}}
blockquote {{
  margin: 16px 0;
  padding: 10px 16px;
  border-left: 3px solid var(--accent);
  background: var(--bg);
  border-radius: 0 8px 8px 0;
  color: var(--muted);
}}
blockquote p:last-child {{ margin-bottom: 0; }}
.callout {{
  margin: 16px 0 18px;
  padding: 13px 16px;
  border-radius: 9px;
  border-left: 4px solid;
}}
.callout-title {{ font-size: 13px; font-weight: 600; margin-bottom: 4px; }}
.callout-body p:last-child {{ margin-bottom: 0; }}
.callout-note {{ background: var(--note-bg); border-color: var(--note-bd); }}
.callout-note .callout-title {{ color: var(--note-fg); }}
.callout-tip {{ background: var(--tip-bg); border-color: var(--tip-bd); }}
.callout-tip .callout-title {{ color: var(--tip-fg); }}
.callout-important {{ background: var(--imp-bg); border-color: var(--imp-bd); }}
.callout-important .callout-title {{ color: var(--imp-fg); }}
.callout-warning {{ background: var(--warn-bg); border-color: var(--warn-bd); }}
.callout-warning .callout-title {{ color: var(--warn-fg); }}
.callout-caution {{ background: var(--caut-bg); border-color: var(--caut-bd); }}
.callout-caution .callout-title {{ color: var(--caut-fg); }}
.table-wrap {{
  overflow-x: auto;
  margin: 16px 0 20px;
  border: 1px solid var(--line);
  border-radius: 9px;
}}
table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}}
th, td {{
  text-align: left;
  padding: 10px 14px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
}}
thead th {{
  background: var(--bg);
  font-weight: 600;
  color: var(--ink);
}}
tbody tr:last-child td {{ border-bottom: 0; }}
details.fold {{
  margin: 16px 0;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--bg);
  overflow: hidden;
}}
details.fold > summary {{
  cursor: pointer;
  padding: 10px 15px;
  font-size: 14px;
  font-weight: 500;
  color: var(--accent);
  user-select: none;
}}
details.fold[open] > summary {{
  border-bottom: 1px solid var(--line);
  background: var(--surface);
}}
.fold-body {{
  padding: 14px 16px 10px;
  background: var(--surface);
}}
.doc-footer {{
  margin-top: 36px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  font-size: 12px;
  color: var(--muted);
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}}
@media (max-width: 900px) {{
  .layout {{ grid-template-columns: 1fr; }}
  .mobile-bar {{ display: flex; }}
  .sidebar {{
    display: none;
    position: fixed;
    inset: 0 auto 0 0;
    width: min(300px, 84vw);
    z-index: 40;
    box-shadow: 12px 0 40px rgba(0, 0, 0, 0.2);
  }}
  .sidebar.open {{ display: flex; }}
  .content-wrap {{ padding: 16px 14px 48px; }}
  article.doc {{ padding: 24px 20px 32px; border-radius: 10px; }}
  .sec-head {{ flex-wrap: wrap; }}
}}
@media print {{
  .sidebar, .mobile-bar, .done-btn, .copy-btn {{ display: none !important; }}
  .layout {{ display: block; }}
  .content-wrap {{ padding: 0; }}
  article.doc {{ border: 0; box-shadow: none; padding: 0; max-width: none; }}
}}
</style>
</head>
<body>
<div class="mobile-bar">
  <button class="icon-btn" id="menuBtn" type="button">目录 ☰</button>
  <span class="brand">{short_title}</span>
  <button class="icon-btn" id="themeBtnMobile" type="button">暗色</button>
</div>
<div class="layout">
  <aside class="sidebar" id="sidebar" aria-label="文档目录">
    <div class="side-top">
      <span class="brand">代码研读手册</span>
      <button class="icon-btn" id="themeBtn" type="button">暗色</button>
    </div>
    <div class="progress-box" id="progressBox">
      <div class="progress-meta"><span>已理解章节</span><span id="progressText">0 / 0</span></div>
      <div class="progress-bar"><div class="progress-fill" id="progressFill"></div></div>
    </div>
    <nav class="toc" id="tocNav">{toc_html}</nav>
  </aside>
  <div class="content-wrap">
    <article class="doc">
      {body_html}
      <footer class="doc-footer">
        <span>源文件：{source_name}</span>
        <span>离线单文件阅读版 · 进度仅保存在本地浏览器</span>
      </footer>
    </article>
  </div>
</div>
<script>
(() => {{
  const STORE_KEY = 'code-study-doc:{storage_id}';
  const THEME_KEY = 'code-study-doc:theme';
  let doneSet = new Set();
  try {{
    const raw = JSON.parse(localStorage.getItem(STORE_KEY) || '[]');
    if (Array.isArray(raw)) doneSet = new Set(raw);
  }} catch {{}}

  const doneBtns = [...document.querySelectorAll('[data-done]')];
  const progressBox = document.getElementById('progressBox');
  const progressText = document.getElementById('progressText');
  const progressFill = document.getElementById('progressFill');

  function syncProgress() {{
    const total = doneBtns.length;
    if (!total) {{
      progressBox.style.display = 'none';
      return;
    }}
    let doneCount = 0;
    doneBtns.forEach(btn => {{
      const id = btn.dataset.done;
      const isDone = doneSet.has(id);
      if (isDone) doneCount++;
      btn.setAttribute('aria-pressed', String(isDone));
      btn.textContent = isDone ? '✓ 已理解' : '标记已理解';
      const tocLink = document.querySelector(`.toc a[href="#${{id}}"] .toc-check`);
      if (tocLink) tocLink.textContent = isDone ? '✓' : '';
    }});
    progressText.textContent = `${{doneCount}} / ${{total}}`;
    progressFill.style.width = `${{Math.round((doneCount / total) * 100)}}%`;
  }}

  doneBtns.forEach(btn => {{
    btn.addEventListener('click', () => {{
      const id = btn.dataset.done;
      if (doneSet.has(id)) doneSet.delete(id);
      else doneSet.add(id);
      try {{ localStorage.setItem(STORE_KEY, JSON.stringify([...doneSet])); }} catch {{}}
      syncProgress();
    }});
  }});
  syncProgress();

  // 复制代码
  document.querySelectorAll('[data-copy]').forEach(btn => {{
    btn.addEventListener('click', async () => {{
      const code = btn.closest('.code-wrap')?.querySelector('pre code')?.textContent || '';
      try {{
        await navigator.clipboard.writeText(code);
        btn.textContent = '已复制';
        setTimeout(() => {{ btn.textContent = '复制'; }}, 1400);
      }} catch {{
        btn.textContent = '请手动复制';
        setTimeout(() => {{ btn.textContent = '复制'; }}, 1400);
      }}
    }});
  }});

  // 主题切换
  function applyTheme(t) {{
    document.documentElement.dataset.theme = t;
    const label = t === 'dark' ? '亮色' : '暗色';
    document.getElementById('themeBtn').textContent = label;
    document.getElementById('themeBtnMobile').textContent = label;
  }}
  let theme = 'light';
  try {{ theme = localStorage.getItem(THEME_KEY) || 'light'; }} catch {{}}
  applyTheme(theme);
  ['themeBtn', 'themeBtnMobile'].forEach(id => {{
    document.getElementById(id).addEventListener('click', () => {{
      theme = theme === 'dark' ? 'light' : 'dark';
      try {{ localStorage.setItem(THEME_KEY, theme); }} catch {{}}
      applyTheme(theme);
    }});
  }});

  // 移动端目录
  const sidebar = document.getElementById('sidebar');
  document.getElementById('menuBtn').addEventListener('click', () => sidebar.classList.toggle('open'));
  document.querySelectorAll('.toc a').forEach(a => {{
    a.addEventListener('click', () => sidebar.classList.remove('open'));
  }});

  // 滚动高亮当前目录项
  const links = [...document.querySelectorAll('.toc a')];
  const targets = links.map(a => document.getElementById(a.getAttribute('href').slice(1))).filter(Boolean);
  if ('IntersectionObserver' in window && targets.length) {{
    const io = new IntersectionObserver(entries => {{
      const visible = entries.filter(e => e.isIntersecting).sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
      if (!visible.length) return;
      const activeId = visible[0].target.id;
      links.forEach(a => a.classList.toggle('active', a.getAttribute('href') === '#' + activeId));
    }}, {{ rootMargin: '-10% 0px -75% 0px' }});
    targets.forEach(el => io.observe(el));
  }}
}})();
</script>
</body>
</html>
"""


def render_markdown_to_html(md_path: Path, title_override: str | None = None) -> str:
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    title = title_override or extract_doc_title(lines, md_path.stem)

    toc: list[dict[str, str | int]] = []
    used_slugs: dict[str, int] = {}
    body_html = parse_blocks(lines, toc, used_slugs)

    toc_items = []
    for item in toc:
        lvl = item["level"]
        check_span = '<span class="toc-check"></span>' if lvl == 2 else ""
        toc_items.append(
            f'<a class="lvl-{lvl}" href="#{item["id"]}">'
            f'<span>{html.escape(str(item["title"]))}</span>{check_span}</a>'
        )
    toc_html = "\n".join(toc_items) or '<span style="font-size:12px;color:var(--muted)">暂无二级目录</span>'
    storage_id = hashlib.sha1(str(md_path.resolve()).encode("utf-8")).hexdigest()[:12]

    return HTML_TEMPLATE.format(
        page_title=html.escape(title),
        short_title=html.escape(title[:18] + ("…" if len(title) > 18 else "")),
        toc_html=toc_html,
        body_html=body_html,
        source_name=html.escape(md_path.name),
        storage_id=storage_id,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="将学习笔记 Markdown 渲染为美观的离线单文件 HTML")
    parser.add_argument("input", help="输入的 Markdown 文件路径")
    parser.add_argument("-o", "--output", help="输出的 HTML 文件路径（默认同目录同名 .html）")
    parser.add_argument("--title", help="自定义页面标题（默认取文档 H1）")
    args = parser.parse_args()

    md_path = Path(args.input).expanduser()
    if not md_path.is_file():
        print(f"错误：找不到输入文件 {md_path}", file=sys.stderr)
        return 1

    out_path = Path(args.output).expanduser() if args.output else md_path.with_suffix(".html")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rendered = render_markdown_to_html(md_path, args.title)
    out_path.write_text(rendered, encoding="utf-8")
    print(f"已生成离线 HTML：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
