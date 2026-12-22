"""Render a sanitized Orca or T3 Code SessionDocument into a self-contained static HTML bundle."""

from __future__ import annotations

import html
import json
import re
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from models import AssetRef, ChatItem, SessionDocument, VisualRef
from pixel_fonts import build_font_face_css
from sanitizer import compact_tool_input

DEFAULT_STYLE = "mira"
VALID_STYLES = ("mira", "pixel")

_VISUAL_TOKEN_RE = re.compile(r"^\[\[orca-visual:(vis-\d+)\]\]$")
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})([^\r\n]*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})\s*$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")
_TASK_RE = re.compile(r"^\[( |x|X)\]\s+(.*)$")
_ALERT_RE = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.IGNORECASE)

_INLINE_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"([^\"]*)\")?\)")
_INLINE_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_ITEM_BADGE_RE = re.compile(r"\[\[orca-item:(\d+)\|([^\]]+)\]\]")
_BOLD_ITALIC_RE = re.compile(r"\*\*\*([^*]+)\*\*\*|___([^_]+)___")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)|(?<![A-Za-z0-9_])_([^_]+)_(?![A-Za-z0-9_])")
_STRIKE_RE = re.compile(r"~~([^~]+)~~")
_AUTOLINK_RE = re.compile(r"(?<![\"'>=(])(https?://[^\s<>\)\]]+)")

_VISUAL_SHIM = """<style id="orca-visual-theme">
:root {
  --background: #f8f6f2;
  --foreground: #16181a;
  --card: #ffffff;
  --card-foreground: #16181a;
  --popover: #ffffff;
  --popover-foreground: #16181a;
  --primary: #16181a;
  --primary-foreground: #f8f6f2;
  --secondary: #f0ede7;
  --secondary-foreground: #16181a;
  --muted: #f4f2ec;
  --muted-foreground: #585e62;
  --accent: #2a58c0;
  --accent-foreground: #ffffff;
  --destructive: #dc2626;
  --destructive-foreground: #ffffff;
  --border: rgba(27, 29, 30, 0.15);
  --input: rgba(27, 29, 30, 0.18);
  --ring: #2a58c0;
  --radius: 0.625rem;
  --font-sans: "Inter", "SF Pro Text", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --font-mono: "JetBrains Mono", "SF Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --chart-1: #2a58c0;
  --chart-2: #1f7a53;
  --chart-3: #ec6a52;
  --chart-4: #7c5ce0;
  --chart-5: #e11d48;
  color-scheme: light;
}
html.dark {
  --background: #111315;
  --foreground: #f4f2ee;
  --card: #181b20;
  --card-foreground: #f4f2ee;
  --popover: #181b20;
  --popover-foreground: #f4f2ee;
  --primary: #f4f2ee;
  --primary-foreground: #111315;
  --secondary: #1b1e22;
  --secondary-foreground: #f4f2ee;
  --muted: #16191d;
  --muted-foreground: #9ca3aa;
  --accent: #6c9bf2;
  --accent-foreground: #111315;
  --destructive: #ef4444;
  --destructive-foreground: #ffffff;
  --border: rgba(248, 246, 242, 0.12);
  --input: rgba(248, 246, 242, 0.16);
  --ring: #6c9bf2;
  --chart-1: #6c9bf2;
  --chart-2: #4ade80;
  --chart-3: #ec6a52;
  --chart-4: #9d85f2;
  --chart-5: #fb7185;
  color-scheme: dark;
}
html[data-style="pixel"] {
  --radius: 0px;
}
html, body {
  background: var(--background);
  color: var(--foreground);
  margin: 0;
  padding: 0;
}
</style>
<script>
(function () {
  function applyTheme(dark) {
    document.documentElement.classList.toggle('dark', !!dark);
    document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
  }
  function applyStyle(style) {
    document.documentElement.setAttribute('data-style', style === 'mira' ? 'mira' : 'pixel');
  }
  try {
    var hash = location.hash || '';
    if (hash.indexOf('theme=dark') !== -1) applyTheme(true);
    else if (hash.indexOf('theme=light') !== -1) applyTheme(false);
    else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) applyTheme(true);
    if (hash.indexOf('style=pixel') !== -1) applyStyle('pixel');
    else applyStyle('mira');
  } catch (e) {}
  var vid = (new URLSearchParams(location.search)).get('vid') || '';
  function postHeight() {
    try {
      var h = Math.max(
        document.documentElement ? document.documentElement.scrollHeight : 0,
        document.body ? document.body.scrollHeight : 0
      );
      if (window.parent && window.parent !== window && h > 0) {
        window.parent.postMessage({ type: 'orca-visual-size', id: vid, height: h }, '*');
      }
    } catch (e) {}
  }
  window.addEventListener('message', function (ev) {
    if (ev && ev.data && ev.data.type === 'orca-visual-theme') {
      applyTheme(ev.data.colorScheme === 'dark');
      if (ev.data.style) applyStyle(ev.data.style);
      setTimeout(postHeight, 30);
    }
  });
  window.addEventListener('load', function () {
    postHeight();
    setTimeout(postHeight, 120);
    setTimeout(postHeight, 500);
    if (typeof ResizeObserver !== 'undefined' && document.body) {
      new ResizeObserver(postHeight).observe(document.body);
    }
  });
})();
</script>"""


def _esc(val: str) -> str:
    return html.escape(val, quote=True)


def _is_safe_href(url: str) -> bool:
    u = url.strip()
    if not u:
        return False
    low = u.lower()
    if low.startswith(("javascript:", "vbscript:", "data:text/html")):
        return False
    return low.startswith(("https://", "http://", "mailto:", "#", "./", "/"))


def _is_safe_img_src(url: str) -> bool:
    u = url.strip()
    low = u.lower()
    if low.startswith(("javascript:", "vbscript:")):
        return False
    return low.startswith(("./assets/", "assets/", "https://", "http://", "data:image/"))


_COPY_ICON_SVG = (
    '<svg class="icon-copy icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>'
    '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>'
    '</svg>'
    '<svg class="icon-copy icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" '
    'shape-rendering="crispEdges" aria-hidden="true">'
    '<rect x="6" y="5" width="8" height="2"/>'
    '<rect x="6" y="7" width="2" height="7"/>'
    '<rect x="12" y="7" width="2" height="7"/>'
    '<rect x="8" y="12" width="4" height="2"/>'
    '<rect x="2" y="2" width="8" height="2"/>'
    '<rect x="2" y="4" width="2" height="7"/>'
    '<rect x="2" y="9" width="3" height="2"/>'
    '</svg>'
    '<svg class="icon-check icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="20 6 9 17 4 12"></polyline>'
    '</svg>'
    '<svg class="icon-check icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" '
    'shape-rendering="crispEdges" aria-hidden="true">'
    '<rect x="2" y="8" width="2" height="2"/>'
    '<rect x="4" y="10" width="2" height="2"/>'
    '<rect x="6" y="12" width="2" height="2"/>'
    '<rect x="8" y="10" width="2" height="2"/>'
    '<rect x="10" y="8" width="2" height="2"/>'
    '<rect x="12" y="6" width="2" height="2"/>'
    '</svg>'
)

_ORCA_MARK_SVG = (
    '<svg class="orca-mark icon-modern" width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
    '<circle cx="12" cy="12" r="9.5" stroke="currentColor" stroke-width="1.8"/>'
    '<path d="M8.5 14.2c1.2 1.8 4.9 1.9 6.8-.3 1.4-1.6 1.2-4.6-.8-6-1.9-1.3-4.9-.8-6.1 1.1-.8 1.3-.7 3.7.1 5.2Z" '
    'fill="currentColor" fill-opacity="0.14" stroke="currentColor" stroke-width="1.6"/>'
    '<circle cx="14.2" cy="10.2" r="1.1" fill="currentColor"/>'
    '</svg>'
    '<svg class="orca-mark icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" '
    'shape-rendering="crispEdges" aria-hidden="true">'
    '<rect x="7" y="1" width="2" height="2"/>'
    '<rect x="6" y="3" width="2" height="2"/>'
    '<rect x="4" y="5" width="9" height="2"/>'
    '<rect x="2" y="7" width="12" height="4"/>'
    '<rect x="1" y="9" width="2" height="2"/>'
    '<rect x="1" y="11" width="1" height="2"/>'
    '<rect x="4" y="11" width="8" height="2"/>'
    '<rect x="5" y="13" width="3" height="1"/>'
    '<rect x="10" y="7" width="2" height="1" fill="var(--bg)"/>'
    '<rect x="6" y="11" width="4" height="1" fill="var(--bg)"/>'
    '</svg>'
)


def _format_inline(text: str) -> str:
    """Format inline markdown safely by shielding code spans first."""
    placeholders: list[str] = []

    def _stash(html_snippet: str) -> str:
        idx = len(placeholders)
        placeholders.append(html_snippet)
        return f"\x00PH{idx}\x00"

    # Extract inline code spans (`...` or ``...``)
    out_parts: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "`":
            tick_len = 1
            while i + tick_len < n and text[i + tick_len] == "`":
                tick_len += 1
            closer = "`" * tick_len
            end = text.find(closer, i + tick_len)
            if end != -1:
                code_body = text[i + tick_len : end]
                if len(code_body) >= 2 and code_body.startswith(" ") and code_body.endswith(" ") and code_body.strip():
                    code_body = code_body[1:-1]
                out_parts.append(_stash(f"<code>{_esc(code_body)}</code>"))
                i = end + tick_len
                continue
        out_parts.append(text[i])
        i += 1

    work = "".join(out_parts)

    # Stash inline images
    def _img_sub(m: re.Match[str]) -> str:
        alt = m.group(1) or ""
        src = m.group(2) or ""
        if not _is_safe_img_src(src):
            return _esc(m.group(0))
        return _stash(
            f'<img class="inline-img chat-img" src="{_esc(src)}" alt="{_esc(alt)}" loading="lazy" />'
        )

    work = _INLINE_IMAGE_RE.sub(_img_sub, work)

    # Stash inline links
    def _link_sub(m: re.Match[str]) -> str:
        label = m.group(1)
        href = m.group(2)
        if not _is_safe_href(href):
            return _esc(label)
        return _stash(
            f'<a href="{_esc(href)}" target="_blank" rel="noopener noreferrer">{_esc(label)}</a>'
        )

    work = _INLINE_LINK_RE.sub(_link_sub, work)

    # Stash Orca item badges
    def _item_sub(m: re.Match[str]) -> str:
        num = m.group(1)
        label = m.group(2)
        return _stash(
            f'<span class="orca-item-pill" title="Orca Item #{_esc(num)}">#{_esc(num)} · {_esc(label)}</span>'
        )

    work = _ITEM_BADGE_RE.sub(_item_sub, work)

    # Escape remaining HTML
    work = _esc(work)

    # Autolink bare URLs
    work = _AUTOLINK_RE.sub(
        lambda m: f'<a href="{m.group(1)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>',
        work,
    )

    # Emphasis
    work = _BOLD_ITALIC_RE.sub(lambda m: f"<strong><em>{m.group(1) or m.group(2)}</em></strong>", work)
    work = _BOLD_RE.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", work)
    work = _ITALIC_RE.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", work)
    work = _STRIKE_RE.sub(lambda m: f"<del>{m.group(1)}</del>", work)

    # Restore placeholders
    for idx, snippet in enumerate(placeholders):
        work = work.replace(f"\x00PH{idx}\x00", snippet)
    return work


def _split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in s:
        if escaped:
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    cells.append("".join(buf).strip())
    return cells


def _parse_table_alignments(sep_line: str) -> list[str] | None:
    cells = _split_table_row(sep_line)
    if not cells:
        return None
    aligns: list[str] = []
    for c in cells:
        cs = c.strip()
        if not re.match(r"^:?-{3,}:?$", cs):
            return None
        if cs.startswith(":") and cs.endswith(":"):
            aligns.append("center")
        elif cs.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _render_visual_card(vis: VisualRef) -> str:
    title = vis.title or vis.original_file
    src = f"./{vis.rel_path}?vid={_esc(vis.visual_id)}"
    return (
        f'<div class="visual-card">'
        f'<div class="visual-head">'
        f'<span class="visual-title">{_esc(title)}</span>'
        f'<a class="visual-open" href="./{_esc(vis.rel_path)}" target="_blank" rel="noopener noreferrer">新标签页打开 ↗</a>'
        f"</div>"
        f'<iframe class="visual-frame" data-visual-id="{_esc(vis.visual_id)}" src="{src}" '
        f'sandbox="allow-scripts" loading="lazy" title="{_esc(title)}"></iframe>'
        f"</div>"
    )


def markdown_to_html(text: str, visuals_by_id: dict[str, VisualRef] | None = None) -> str:
    """Convert Markdown text (with fenced blocks, tables, lists, alerts, visuals) into safe HTML."""
    if not text or not text.strip():
        return ""
    visuals_by_id = visuals_by_id or {}
    lines = text.splitlines()
    n = len(lines)
    i = 0
    blocks: list[str] = []

    def _collect_list(start_idx: int) -> tuple[str, int]:
        first = lines[start_idx]
        m_ul = _UL_RE.match(first)
        m_ol = _OL_RE.match(first)
        is_ol = m_ol is not None and m_ul is None
        base_indent = len((m_ol if is_ol else m_ul).group(1))  # type: ignore[union-attr]
        tag = "ol" if is_ol else "ul"
        items_html: list[str] = []
        idx = start_idx

        while idx < n:
            cur = lines[idx]
            if not cur.strip():
                if idx + 1 < n and ((_OL_RE.match(lines[idx + 1]) if is_ol else _UL_RE.match(lines[idx + 1]))):
                    idx += 1
                    continue
                break
            cur_ul = _UL_RE.match(cur)
            cur_ol = _OL_RE.match(cur)
            matched = cur_ol if is_ol else cur_ul
            if not matched:
                # Could be indented continuation or nested list
                leading = len(cur) - len(cur.lstrip(" "))
                if leading > base_indent and (cur_ul or cur_ol):
                    nested_html, idx = _collect_list(idx)
                    if items_html:
                        items_html[-1] = items_html[-1][:-5] + nested_html + "</li>"
                    continue
                break
            indent = len(matched.group(1))
            if indent < base_indent:
                break
            if indent > base_indent:
                nested_html, idx = _collect_list(idx)
                if items_html:
                    items_html[-1] = items_html[-1][:-5] + nested_html + "</li>"
                continue

            body_text = matched.group(3) if is_ol else matched.group(2)
            idx += 1
            # Gather multi-line continuation lines
            cont_lines: list[str] = [body_text]
            while idx < n:
                nxt = lines[idx]
                if not nxt.strip():
                    break
                if _UL_RE.match(nxt) or _OL_RE.match(nxt) or _FENCE_OPEN_RE.match(nxt) or _HEADING_RE.match(nxt):
                    break
                if nxt.startswith(("  ", "\t")):
                    cont_lines.append(nxt.strip())
                    idx += 1
                else:
                    break
            joined = " ".join(cont_lines).strip()
            task_m = _TASK_RE.match(joined)
            if task_m and not is_ol:
                checked = " checked" if task_m.group(1).lower() == "x" else ""
                items_html.append(
                    f'<li class="task-item"><input type="checkbox" disabled{checked} /> '
                    f'<span>{_format_inline(task_m.group(2))}</span></li>'
                )
            else:
                items_html.append(f"<li>{_format_inline(joined)}</li>")

        return f"<{tag}>{''.join(items_html)}</{tag}>", idx

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Inline Orca visual token
        vm = _VISUAL_TOKEN_RE.match(stripped)
        if vm:
            vis = visuals_by_id.get(vm.group(1))
            if vis is not None:
                blocks.append(_render_visual_card(vis))
                i += 1
                continue

        # Fenced code block
        fm = _FENCE_OPEN_RE.match(line)
        if fm:
            marker = fm.group(1)
            fchar, flen = marker[0], len(marker)
            lang = fm.group(2).strip().split()[0] if fm.group(2).strip() else ""
            i += 1
            code_lines: list[str] = []
            while i < n:
                cline = lines[i]
                cstrip = cline.strip()
                if cstrip.startswith(fchar * flen) and set(cstrip) == {fchar}:
                    i += 1
                    break
                code_lines.append(cline)
                i += 1
            code_txt = "\n".join(code_lines)
            lang_label = _esc(lang or "text")
            lang_cls = _esc(re.sub(r"[^A-Za-z0-9_-]", "", lang.lower()) or "text")
            blocks.append(
                f'<div class="code-block">'
                f'<div class="code-head"><span class="code-lang">{lang_label}</span>'
                f'<button type="button" class="copy-btn" data-copy aria-label="复制代码">{_COPY_ICON_SVG}<span>复制</span></button></div>'
                f'<pre><code class="language-{lang_cls}">{_esc(code_txt)}</code></pre>'
                f"</div>"
            )
            continue

        # Horizontal rule
        if _HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # Heading
        hm = _HEADING_RE.match(line)
        if hm:
            level = min(6, len(hm.group(1)))
            blocks.append(f"<h{level}>{_format_inline(hm.group(2).strip())}</h{level}>")
            i += 1
            continue

        # Blockquote / Alert
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_line = lines[i].lstrip()
                if q_line.startswith("> "):
                    q_lines.append(q_line[2:])
                elif q_line.startswith(">"):
                    q_lines.append(q_line[1:])
                i += 1
            alert_m = _ALERT_RE.match(q_lines[0].strip()) if q_lines else None
            if alert_m:
                kind = alert_m.group(1).lower()
                title_case = kind.capitalize()
                inner_html = markdown_to_html("\n".join(q_lines[1:]), visuals_by_id)
                blocks.append(
                    f'<div class="md-alert md-alert-{kind}">'
                    f'<div class="md-alert-title">{title_case}</div>'
                    f'<div class="md-alert-body">{inner_html}</div></div>'
                )
            else:
                inner_html = markdown_to_html("\n".join(q_lines), visuals_by_id)
                blocks.append(f"<blockquote>{inner_html}</blockquote>")
            continue

        # Markdown table
        if "|" in line and i + 1 < n:
            aligns = _parse_table_alignments(lines[i + 1])
            if aligns is not None:
                headers = _split_table_row(line)
                i += 2
                body_rows: list[list[str]] = []
                while i < n and lines[i].strip() and "|" in lines[i]:
                    if _FENCE_OPEN_RE.match(lines[i]):
                        break
                    body_rows.append(_split_table_row(lines[i]))
                    i += 1
                def _th_cls(raw_h: str) -> str:
                    plain_h = re.sub(r"[`*_~]", "", raw_h).strip()
                    # Short headers (<= 6 CJK chars or <= 12 ASCII chars) stay single-line;
                    # longer headers wrap cleanly with balanced lines instead of stretching columns.
                    visual_len = sum(2 if ord(ch) > 127 else 1 for ch in plain_h)
                    return ' class="th-short"' if visual_len <= 12 else ""

                ths = "".join(
                    f'<th{_th_cls(h)} style="text-align:{aligns[idx] if idx < len(aligns) else "left"}">'
                    f"{_format_inline(h)}</th>"
                    for idx, h in enumerate(headers)
                )
                trs: list[str] = []
                for row in body_rows:
                    tds = "".join(
                        f'<td style="text-align:{aligns[idx] if idx < len(aligns) else "left"}">'
                        f"{_format_inline(row[idx] if idx < len(row) else '')}</td>"
                        for idx in range(max(len(headers), len(row)))
                    )
                    trs.append(f"<tr>{tds}</tr>")
                blocks.append(
                    f'<div class="table-wrap"><table><thead><tr>{ths}</tr></thead>'
                    f"<tbody>{''.join(trs)}</tbody></table></div>"
                )
                continue

        # Lists
        if _UL_RE.match(line) or _OL_RE.match(line):
            list_html, i = _collect_list(i)
            blocks.append(list_html)
            continue

        # Paragraph
        p_lines: list[str] = [line]
        i += 1
        while i < n:
            nxt = lines[i]
            nst = nxt.strip()
            if not nst:
                break
            if (
                _FENCE_OPEN_RE.match(nxt)
                or _HEADING_RE.match(nxt)
                or _HR_RE.match(nxt)
                or nst.startswith(">")
                or _UL_RE.match(nxt)
                or _OL_RE.match(nxt)
                or _VISUAL_TOKEN_RE.match(nst)
            ):
                break
            if "|" in nxt and i + 1 < n and _parse_table_alignments(lines[i + 1]) is not None:
                break
            p_lines.append(nxt)
            i += 1

        joined_p = "<br />\n".join(_format_inline(pl) for pl in p_lines)
        blocks.append(f"<p>{joined_p}</p>")

    return "\n".join(blocks)


def _format_ts(ms: int) -> str:
    if not ms:
        return ""
    try:
        dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _inject_visual_shim(raw_html: str) -> str:
    if "</head>" in raw_html:
        return raw_html.replace("</head>", _VISUAL_SHIM + "\n</head>", 1)
    if "<head>" in raw_html:
        return raw_html.replace("<head>", "<head>\n" + _VISUAL_SHIM, 1)
    return _VISUAL_SHIM + "\n" + raw_html


_ZOOM_HINT_SVG = (
    '<svg class="icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="11" cy="11" r="7"></circle>'
    '<line x1="21" y1="21" x2="16.65" y2="16.65"></line>'
    '<line x1="11" y1="8" x2="11" y2="14"></line>'
    '<line x1="8" y1="11" x2="14" y2="11"></line>'
    '</svg>'
    '<svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" '
    'shape-rendering="crispEdges" aria-hidden="true">'
    '<rect x="5" y="2" width="4" height="2"/>'
    '<rect x="3" y="4" width="2" height="4"/>'
    '<rect x="9" y="4" width="2" height="4"/>'
    '<rect x="5" y="8" width="4" height="2"/>'
    '<rect x="6" y="5" width="2" height="2"/>'
    '<rect x="10" y="10" width="2" height="2"/>'
    '<rect x="12" y="12" width="2" height="2"/>'
    '</svg>'
)


def _render_image_gallery(images: list[AssetRef]) -> str:
    if not images:
        return ""
    cols = "one" if len(images) == 1 else ("two" if len(images) == 2 else "many")
    tiles = []
    for img in images:
        alt = img.alt or Path(img.rel_path).name
        tiles.append(
            f'<button type="button" class="img-tile" data-lightbox-src="./{_esc(img.rel_path)}" '
            f'data-lightbox-alt="{_esc(alt)}">'
            f'<img class="chat-img" src="./{_esc(img.rel_path)}" alt="{_esc(alt)}" loading="lazy" />'
            f'<span class="img-zoom-hint" aria-hidden="true">{_ZOOM_HINT_SVG}</span>'
            f"</button>"
        )
    return f'<div class="img-grid {cols}">{"".join(tiles)}</div>'


def _render_question_card(item: ChatItem) -> str:
    meta = item.meta or {}
    questions = meta.get("questions") or []
    resolution = meta.get("resolution") or {}
    if not questions and meta.get("question"):
        questions = [{"id": "q1", "question": meta.get("question"), "options": []}]

    answers_map: dict[str, list[str]] = {}
    for ans in resolution.get("answers") or []:
        if isinstance(ans, dict):
            answers_map[str(ans.get("questionId") or "")] = [str(x) for x in (ans.get("optionIds") or [])]

    parts: list[str] = []
    for q in questions:
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or "q1")
        qtext = str(q.get("question") or q.get("header") or "")
        opts = {str(o.get("id")): str(o.get("label") or "") for o in (q.get("options") or []) if isinstance(o, dict)}
        chosen_ids = answers_map.get(qid, [])
        if not chosen_ids and resolution.get("selectedOptionId"):
            chosen_ids = [str(resolution["selectedOptionId"])]
        chosen_labels = [opts.get(cid, cid) for cid in chosen_ids if cid]
        ans_html = (
            "".join(f'<span class="q-answer-pill">{_esc(lbl)}</span>' for lbl in chosen_labels)
            if chosen_labels
            else '<span class="q-pending">待确认</span>'
        )
        parts.append(
            f'<div class="q-row"><div class="q-title">{_esc(qtext)}</div>'
            f'<div class="q-ans">已选：{ans_html}</div></div>'
        )
    if not parts:
        return ""
    return f'<div class="question-card"><div class="q-badge">交互确认</div>{"".join(parts)}</div>'


def _codex_activity(items: list[ChatItem], images: list[AssetRef], mode: str) -> str:
    """Summarize recorded UI events without interpolating commands, results or tool arguments."""
    counts = Counter(it.meta["name"] for it in items if it.kind == "tool-call")
    if not counts:
        return ""
    counts.pop("查看图像", None)
    steps = " · ".join(f"{_esc(k)} {v} 次" for k, v in counts.items())
    if not steps and not images and mode == "standard":
        return ""
    details = ""
    if mode == "full":
        for item in items:
            if item.kind == "tool-call":
                time = _format_ts(item.observed_at)
                details += f'<li>{_esc(time)}　{_esc(item.meta["name"])}　{_esc(item.meta["status"])}</li>'
        steps = f'<details><summary>{steps or "查看图像"}</summary><ol>{details}</ol></details>'
    gallery = ""
    if images:
        gallery = (
            '<div class="codex-pics"><button type="button" class="codex-toggle" aria-expanded="false">'
            f'已查看 {len(images)} 张图像<span>展开全部</span></button>'
            f'{_render_image_gallery(images)}</div>'
        )
    return f'<section class="codex-log">{steps}{gallery}</section>'


def _render_activity_group(items: list[ChatItem]) -> str:
    if not items:
        return ""
    rows: list[str] = []
    for it in items:
        if it.kind == "message" and it.role == "reasoning":
            preview = " ".join(it.text.strip().splitlines())[:90]
            rows.append(
                f'<details class="activity-item">'
                f'<summary><span class="act-tag">思考</span>'
                f'<span class="act-summary">{_esc(preview or "推理过程")}</span></summary>'
                f'<div class="act-body md-prose">{markdown_to_html(it.text)}</div>'
                f"</details>"
            )
        elif it.kind == "tool-call":
            name = str(it.meta.get("name") or "tool")
            inp = compact_tool_input(it.meta.get("input"))
            code = it.meta.get("exitCode")
            exit_badge = f'<span class="act-exit">exit {code}</span>' if code is not None else ""
            out_block = f'<pre class="act-pre">{_esc(it.text)}</pre>' if it.text.strip() else ""
            inp_block = (
                f'<pre class="act-pre act-in">{_esc(json.dumps(it.meta.get("input"), ensure_ascii=False, indent=2))}</pre>'
                if it.meta.get("input") is not None
                else ""
            )
            rows.append(
                f'<details class="activity-item">'
                f'<summary><span class="act-tag tool">{_esc(name)}</span>'
                f'<span class="act-summary">{_esc(inp)}</span>{exit_badge}</summary>'
                f'<div class="act-body">{inp_block}{out_block}</div>'
                f"</details>"
            )
        elif it.kind == "diff":
            path = str(it.meta.get("path") or "diff")
            rows.append(
                f'<details class="activity-item">'
                f'<summary><span class="act-tag diff">变更</span>'
                f'<span class="act-summary">{_esc(path)}</span></summary>'
                f'<div class="act-body"><pre class="act-pre">{_esc(it.text)}</pre></div>'
                f"</details>"
            )
        elif it.kind in ("bot-item-note", "agent-handoff"):
            rows.append(
                f'<details class="activity-item">'
                f'<summary><span class="act-tag">{_esc(it.kind)}</span>'
                f'<span class="act-summary">{_esc(json.dumps(it.meta, ensure_ascii=False)[:100])}</span></summary>'
                f'<div class="act-body"><pre class="act-pre">{_esc(json.dumps(it.meta, ensure_ascii=False, indent=2))}</pre></div>'
                f"</details>"
            )
    return f'<div class="activity-group">{"".join(rows)}</div>'


_FENCE_BLOCK_PLAIN_RE = re.compile(r"(^|\n)\s*(`{3,}|~{3,})[^\n]*\n[\s\S]*?(?:\n\s*\2[ \t]*(?=\n|$)|$)")
_TABLE_SEP_LINE_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_INLINE_VISUAL_ANY_RE = re.compile(r"\[\[orca-visual:(vis-\d+)\]\]")


def _strip_markdown_plain(md_text: str) -> str:
    """Reduce Markdown text into clean plain text suitable for minimap excerpts and titles."""
    if not md_text or not md_text.strip():
        return ""

    text = md_text.replace("\r\n", "\n").replace("\r", "\n")
    text = _FENCE_BLOCK_PLAIN_RE.sub(lambda m: f"{m.group(1)}[代码] ", text)
    text = _INLINE_VISUAL_ANY_RE.sub("", text)
    text = _ITEM_BADGE_RE.sub(lambda m: m.group(2), text)
    text = _INLINE_IMAGE_RE.sub(" [图片] ", text)
    text = _INLINE_LINK_RE.sub(lambda m: m.group(1), text)

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _HR_RE.match(line) or _TABLE_SEP_LINE_RE.match(line):
            continue
        line = re.sub(r"^#{1,6}\s+", "", line)
        while line.startswith(">"):
            line = line[1:].lstrip()
        if _ALERT_RE.match(line):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"^\d+\.\s+", "", line)
        line = _TASK_RE.sub(lambda m: m.group(2), line)
        if "|" in line:
            line = " ".join(part.strip() for part in line.split("|") if part.strip())
        line = _BOLD_ITALIC_RE.sub(lambda m: m.group(1) or m.group(2), line)
        line = _BOLD_RE.sub(lambda m: m.group(1) or m.group(2), line)
        line = _ITALIC_RE.sub(lambda m: m.group(1) or m.group(2), line)
        line = _STRIKE_RE.sub(lambda m: m.group(1), line)
        line = re.sub(r"`+([^`]*)`+", r"\1", line)
        if line:
            cleaned_lines.append(line)

    return re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()


def _extract_turn_signals(md_text: str) -> tuple[int, int, bool]:
    """Count non-fenced visual tokens, inline markdown images, and fenced code blocks."""
    if not md_text or not md_text.strip():
        return (0, 0, False)
    vis_count = 0
    inline_imgs = 0
    has_code = False
    in_fence = False
    fchar = ""
    flen = 0
    for line in md_text.splitlines():
        if not in_fence:
            fm = _FENCE_OPEN_RE.match(line)
            if fm:
                marker = fm.group(1)
                fchar, flen = marker[0], len(marker)
                in_fence = True
                has_code = True
                continue
        else:
            cstrip = line.strip()
            if cstrip.startswith(fchar * flen) and set(cstrip) == {fchar}:
                in_fence = False
            continue
        stripped = line.strip()
        if _VISUAL_TOKEN_RE.match(stripped):
            vis_count += 1
        inline_imgs += len(_INLINE_IMAGE_RE.findall(line))
    return (vis_count, inline_imgs, has_code)


def _clip_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def render_bundle(
    doc: SessionDocument,
    out_dir: str | Path,
    *,
    mode: str = "clean",
    style: str = DEFAULT_STYLE,
) -> Path:
    """Write index.html and copied assets/visuals into out_dir."""
    if style not in VALID_STYLES:
        raise ValueError(f"Unsupported style: {style!r} (expected one of {VALID_STYLES})")
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    app_name = doc.app or "Orca"

    # Copy image assets
    for asset in doc.assets:
        target = dest / asset.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if asset.data is not None:
            target.write_bytes(asset.data)
        else:
            shutil.copy2(asset.source_path, target)

    # Copy and patch visual HTML files
    visuals_by_id = {v.visual_id: v for v in doc.visuals}
    for vis in doc.visuals:
        target = dest / vis.rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = Path(vis.source_path).read_text(encoding="utf-8", errors="replace")
        target.write_text(_inject_visual_shim(raw), encoding="utf-8")

    # Build timeline HTML + structured minimap/TOC entries
    stream_parts: list[str] = []
    toc_records: list[dict[str, Any]] = []
    activity_buf: list[ChatItem] = []
    user_turn_idx = 0
    # Group the images once per question, even when progress messages split the activity.
    process_images: dict[int, list[AssetRef]] = {}
    if doc.host == "codex":
        turn = 0
        for item in doc.items:
            if item.kind == "message" and item.role == "user":
                turn += 1
            elif item.kind == "tool-call" and item.images:
                process_images.setdefault(turn, []).extend(item.images)

    def _flush_activity() -> None:
        if activity_buf:
            if doc.host == "codex":
                pics = process_images.pop(user_turn_idx, [])
                if toc_records:
                    toc_records[-1]["img_count"] += len(pics)
                stream_parts.append(_codex_activity(activity_buf, pics, mode))
            else:
                stream_parts.append(_render_activity_group(activity_buf))
            activity_buf.clear()

    for it in doc.items:
        if it.kind == "context-clear":
            _flush_activity()
            stream_parts.append('<div class="context-divider"><span>上下文已清空</span></div>')
            continue

        if it.kind == "message" and it.role == "user":
            _flush_activity()
            if user_turn_idx > 0:
                stream_parts.append('<hr class="exchange-sep" />')
            user_turn_idx += 1
            anchor = f"turn-{user_turn_idx}"
            ts_str = _format_ts(it.observed_at)
            title_plain = _strip_markdown_plain(it.text)
            if not title_plain and it.images:
                title_plain = f"[图片附件 × {len(it.images)}]"
            turn_title = _clip_text(title_plain or f"Turn {user_turn_idx}", 96)
            toc_records.append(
                {
                    "id": anchor,
                    "index": user_turn_idx,
                    "title": turn_title,
                    "excerpt_parts": [],
                    "ts": ts_str,
                    "img_count": len(it.images),
                    "vis_count": 0,
                    "has_code": False,
                }
            )
            body_html = markdown_to_html(it.text, visuals_by_id) if it.text.strip() else ""
            gallery_html = _render_image_gallery(it.images)
            if doc.host == "codex" and mode != "clean" and it.meta.get("duration_ms"):
                minutes, seconds = divmod(max(0, int(it.meta["duration_ms"])) // 1000, 60)
                elapsed = (f"{minutes} 分钟 " if minutes else "") + f"{seconds} 秒"
                ts_str = f"{ts_str} · 用时 {elapsed}"
            ts_outside = f'<div class="msg-user-time">{_esc(ts_str)}</div>' if ts_str else ""
            prose_block = f'<div class="md-prose user-prose">{body_html}</div>' if body_html else ""
            stream_parts.append(
                f'<section class="msg-user-wrap" id="{anchor}">'
                f'<div class="msg-user-card">'
                f"{prose_block}"
                f"{gallery_html}"
                f"</div>"
                f"{ts_outside}"
                f"</section>"
            )
            continue

        if it.kind == "message" and it.role == "assistant":
            _flush_activity()
            inline = int(it.meta.get("inline", 0)) if doc.host == "codex" else 0
            attachments = it.images[:-inline] if inline else it.images
            if toc_records:
                rec = toc_records[-1]
                plain_reply = _strip_markdown_plain(it.text)
                if plain_reply:
                    rec["excerpt_parts"].append(plain_reply)
                vis_cnt, inline_img_cnt, has_code = _extract_turn_signals(it.text)
                rec["vis_count"] += vis_cnt
                rec["img_count"] += len(attachments) + inline_img_cnt
                rec["has_code"] = rec["has_code"] or has_code
                if not rec["ts"]:
                    rec["ts"] = _format_ts(it.observed_at)

            body_html = markdown_to_html(it.text, visuals_by_id) if it.text.strip() else ""
            gallery_html = _render_image_gallery(attachments)
            ts_str = _format_ts(it.observed_at)
            ts_span = f'<span class="turn-time">· {_esc(ts_str)}</span>' if ts_str else ""
            asst_head = (
                f'<div class="msg-asst-meta">'
                f"{_ORCA_MARK_SVG}"
                f'<span class="asst-name">{_esc(app_name)}</span>'
                f'<span class="asst-provider">{_esc(doc.provider)}</span>'
                f"{ts_span}"
                f"</div>"
            )
            stream_parts.append(
                f'<article class="msg-assistant">{asst_head}'
                f'<div class="md-prose">{body_html}</div>{gallery_html}</article>'
            )
            continue

        if it.kind == "question":
            _flush_activity()
            q_html = _render_question_card(it)
            if q_html:
                stream_parts.append(q_html)
            continue

        activity_buf.append(it)

    _flush_activity()

    if not stream_parts:
        stream_parts.append('<div class="empty-state">该会话在当前导出模式下没有可展示的消息内容。</div>')

    minimap_ticks: list[str] = []
    toc_items_list: list[str] = []
    for idx, rec in enumerate(toc_records):
        aid = rec["id"]
        t_idx = rec["index"]
        title_txt = rec["title"]
        ts = rec["ts"]
        img_cnt = int(rec["img_count"])
        vis_cnt = int(rec["vis_count"])
        has_code = bool(rec["has_code"])

        joined_excerpt = " ".join(rec["excerpt_parts"]).strip()
        if not joined_excerpt:
            if vis_cnt > 0:
                joined_excerpt = "包含交互可视化组件"
            elif img_cnt > 0:
                joined_excerpt = f"包含 {img_cnt} 张图片"
            else:
                joined_excerpt = "暂无文字回复"
        excerpt_txt = _clip_text(joined_excerpt, 200)

        if vis_cnt > 0:
            footer_kind = "visual"
            footer_text = f"交互可视化 · {ts}" if ts else f"交互可视化 · 第 {t_idx} 轮"
        elif img_cnt > 0:
            footer_kind = "image"
            footer_text = f"{img_cnt} 张图片 · {ts}" if ts else f"{img_cnt} 张图片 · 第 {t_idx} 轮"
        elif has_code:
            footer_kind = "code"
            footer_text = f"含代码 · {ts}" if ts else f"含代码 · 第 {t_idx} 轮"
        else:
            footer_kind = "turn"
            footer_text = f"第 {t_idx} 轮 · {ts}" if ts else f"第 {t_idx} 轮"

        dist = min(3, idx)
        minimap_ticks.append(
            f'<button type="button" class="minimap-tick" '
            f'data-target="{_esc(aid)}" data-idx="{idx}" data-dist="{dist}" '
            f'data-title="{_esc(title_txt)}" data-excerpt="{_esc(excerpt_txt)}" '
            f'data-footer="{_esc(footer_text)}" data-footer-kind="{_esc(footer_kind)}" '
            f'aria-label="第 {t_idx} 轮：{_esc(title_txt)}">'
            f'<span class="tick-bar" aria-hidden="true"></span>'
            f"</button>"
        )
        toc_items_list.append(
            f'<a class="toc-item" href="#{_esc(aid)}">'
            f'<div class="toc-item-top">'
            f'<span class="toc-num">{t_idx}</span>'
            f'<span class="toc-text">{_esc(title_txt)}</span>'
            f"</div>"
            f'<div class="toc-excerpt">{_esc(excerpt_txt)}</div>'
            f'<div class="toc-meta">{_esc(footer_text)}</div>'
            f"</a>"
        )

    minimap_ticks_html = "".join(minimap_ticks)
    minimap_hidden_attr = "" if toc_records else " hidden"
    mobile_nav_hidden_attr = "" if len(toc_records) >= 2 else " hidden"
    toc_html = "".join(toc_items_list) or '<div class="toc-empty">暂无提问目录</div>'

    provider_label = doc.provider.capitalize() if doc.provider else app_name
    mode_label = {"clean": "纯净对话", "standard": "含思考与工具摘要", "full": "完整详情"}.get(mode, mode)
    if doc.host == "codex":
        provider_label = "OpenAI"
        mode_label = {"clean": "纯净对话", "standard": "操作摘要与过程图", "full": "操作时间线与过程图"}[mode]
    updated_str = _format_ts(doc.updated_at or doc.created_at)

    tail_parts = [f"{user_turn_idx} 轮对话"]
    if mode != "clean":
        tail_parts.append(mode_label)
    if updated_str:
        tail_parts.append(updated_str)
    doc_meta_tail = " · ".join(tail_parts)

    font_seed_parts = [doc.title, doc_meta_tail, mode_label]
    for it in doc.items:
        if it.text:
            font_seed_parts.append(it.text)
    font_seed_parts.extend(rec["title"] for rec in toc_records)
    font_seed_text = "\n".join(font_seed_parts)

    page_html = _HTML_TEMPLATE.format(
        title=_esc(doc.title),
        app_name=_esc(app_name),
        provider=_esc(provider_label),
        mode_badge=_esc(mode_label),
        doc_meta_tail=_esc(doc_meta_tail),
        default_style=_esc(style),
        pixel_font_css=build_font_face_css(used_text=font_seed_text, assets_dir=dest / "assets"),
        turn_count=user_turn_idx,
        updated_at=_esc(updated_str),
        toc_items=toc_html,
        minimap_ticks=minimap_ticks_html,
        minimap_hidden_attr=minimap_hidden_attr,
        mobile_nav_hidden_attr=mobile_nav_hidden_attr,
        stream_html="\n".join(stream_parts),
    )
    (dest / "index.html").write_text(page_html, encoding="utf-8")
    return dest


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN" data-default-style="{default_style}" data-style="{default_style}">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<meta name="robots" content="noindex, nofollow, noarchive" />
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none'%3E%3Ccircle cx='12' cy='12' r='10' fill='%232a58c0'/%3E%3Cpath d='M8.5 14.2c1.2 1.8 4.9 1.9 6.8-.3 1.4-1.6 1.2-4.6-.8-6-1.9-1.3-4.9-.8-6.1 1.1-.8 1.3-.7 3.7.1 5.2Z' fill='%23ffffff' fill-opacity='0.22' stroke='%23ffffff' stroke-width='1.7'/%3E%3Ccircle cx='14.2' cy='10.2' r='1.3' fill='%23ffffff'/%3E%3C/svg%3E" />
<title>{title} | Session Share</title>
<script>
(function () {{
  try {{
    var saved = localStorage.getItem('orca-share-theme');
    var dark = saved ? saved === 'dark' : (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.classList.toggle('dark', dark);
    document.documentElement.style.colorScheme = dark ? 'dark' : 'light';

    var defStyle = document.documentElement.getAttribute('data-default-style') || 'mira';
    var qStyle = (new URLSearchParams(location.search)).get('style');
    var styleKey = 'orca-share-style:' + defStyle + ':' + (location.pathname || '/');
    var sStyle = localStorage.getItem(styleKey);
    var resolvedStyle = (qStyle === 'pixel' || qStyle === 'mira')
      ? qStyle
      : ((sStyle === 'pixel' || sStyle === 'mira') ? sStyle : defStyle);
    document.documentElement.setAttribute('data-style', resolvedStyle);
  }} catch (e) {{}}
}})();
</script>
<style>
{pixel_font_css}
:root {{
  --bg: #f8f6f2;
  --dot-color: rgba(27, 29, 30, 0.11);
  --fg: #16181a;
  --surface: #f0ede7;
  --surface-subtle: #f4f2ec;
  --card: #ffffff;
  --muted-fg: #585e62;
  --border: rgba(27, 29, 30, 0.15);
  --border-strong: rgba(27, 29, 30, 0.28);
  --accent: #2a58c0;
  --accent-fg: #ffffff;
  --accent-soft: rgba(42, 88, 192, 0.10);
  --coral: #ec6a52;
  --violet: #7c5ce0;
  --user-bubble-bg: #e9effb;
  --user-bubble-border: rgba(42, 88, 192, 0.16);
  --code-head: #f0ede7;
  --inline-code-bg: rgba(22, 24, 26, 0.06);
  --shadow-card: 0 1px 2px rgba(27, 29, 30, 0.05), 0 4px 12px -4px rgba(27, 29, 30, 0.05);
  --shadow-popover: 0 0 12px -1px rgba(30, 29, 26, 0.10), 0 12px 28px -10px rgba(30, 29, 26, 0.22);
  --shadow-mira-offset: 2px 2px 0 #2a58c0;
  --tick-d1: rgba(22, 24, 26, 0.42);
  --tick-d2: rgba(22, 24, 26, 0.25);
  --tick-d3: rgba(22, 24, 26, 0.15);
  --font-sans: "Inter", "SF Pro Text", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --font-mono: "JetBrains Mono", "SF Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --text-heading: 1.1875rem;
  --text-body: 0.96875rem;
  --text-sm: 0.8125rem;
  --ease-out-expo: cubic-bezier(0.16, 1, 0.3, 1);
  --ease-spring: cubic-bezier(0.34, 1.56, 0.64, 1);
  --ease-smooth: cubic-bezier(0.22, 1, 0.36, 1);
  --hl-kw: #6d28d9;
  --hl-str: #047857;
  --hl-num: #b45309;
  --hl-com: #585e62;
}}
html.dark {{
  --bg: #111315;
  --dot-color: rgba(248, 246, 242, 0.08);
  --fg: #f4f2ee;
  --surface: #1b1e22;
  --surface-subtle: #16191d;
  --card: #181b20;
  --muted-fg: #9ca3aa;
  --border: rgba(248, 246, 242, 0.12);
  --border-strong: rgba(248, 246, 242, 0.24);
  --accent: #6c9bf2;
  --accent-fg: #0e131a;
  --accent-soft: rgba(108, 155, 242, 0.14);
  --user-bubble-bg: #1b2538;
  --user-bubble-border: rgba(108, 155, 242, 0.22);
  --code-head: #1f2329;
  --inline-code-bg: rgba(248, 246, 242, 0.09);
  --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.24), 0 6px 16px -4px rgba(0, 0, 0, 0.28);
  --shadow-popover: 0 0 16px -1px rgba(0, 0, 0, 0.42), 0 14px 32px -10px rgba(0, 0, 0, 0.56);
  --shadow-mira-offset: 2px 2px 0 #6c9bf2;
  --tick-d1: rgba(244, 242, 238, 0.48);
  --tick-d2: rgba(244, 242, 238, 0.28);
  --tick-d3: rgba(244, 242, 238, 0.16);
  --hl-kw: #c084fc;
  --hl-str: #34d399;
  --hl-num: #fbbf24;
  --hl-com: #9ca3aa;
}}
*, *::before, *::after {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
  margin: 0;
  background-color: var(--bg);
  background-image: radial-gradient(var(--dot-color) 1px, transparent 1px);
  background-size: 24px 24px;
  color: var(--fg);
  font-family: var(--font-sans);
  font-size: var(--text-body);
  line-height: 1.72;
  -webkit-font-smoothing: antialiased;
}}
:focus-visible {{
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}}

@keyframes doc-enter {{
  from {{ opacity: 0; transform: translateY(10px); }}
  to {{ opacity: 1; transform: translateY(0); }}
}}
@keyframes accent-sweep {{
  from {{ transform: scaleX(0); }}
  to {{ transform: scaleX(1); }}
}}
@keyframes bm-pop {{
  0% {{ transform: scale(1); }}
  38% {{ transform: scale(1.28); }}
  70% {{ transform: scale(0.92); }}
  100% {{ transform: scale(1); }}
}}
@keyframes turn-arrive {{
  0% {{ box-shadow: 0 0 0 0 var(--accent-soft); }}
  28% {{ box-shadow: 0 0 0 4px var(--accent-soft), 0 0 0 1.5px var(--accent); }}
  100% {{ box-shadow: 0 0 0 0 transparent; }}
}}
@keyframes px-turn-arrive {{
  0% {{
    box-shadow:
      0 -2px 0 0 var(--px-user-border),
      0 2px 0 0 var(--px-user-border),
      -2px 0 0 0 var(--px-user-border),
      2px 0 0 0 var(--px-user-border),
      inset 2px 2px 0 0 var(--px-user-hi),
      inset -2px -2px 0 0 var(--px-user-lo),
      0 4px 0 0 var(--px-user-drop);
  }}
  35% {{
    box-shadow:
      0 -2px 0 0 var(--accent),
      0 2px 0 0 var(--accent),
      -2px 0 0 0 var(--accent),
      2px 0 0 0 var(--accent),
      inset 2px 2px 0 0 var(--accent-soft),
      inset -2px -2px 0 0 var(--accent-soft),
      0 4px 0 0 var(--accent);
  }}
  100% {{
    box-shadow:
      0 -2px 0 0 var(--px-user-border),
      0 2px 0 0 var(--px-user-border),
      -2px 0 0 0 var(--px-user-border),
      2px 0 0 0 var(--px-user-border),
      inset 2px 2px 0 0 var(--px-user-hi),
      inset -2px -2px 0 0 var(--px-user-lo),
      0 4px 0 0 var(--px-user-drop);
  }}
}}
@keyframes nudge-up {{
  0%, 100% {{ transform: translateY(0); }}
  45% {{ transform: translateY(-2.5px); }}
}}
@keyframes nudge-down {{
  0%, 100% {{ transform: translateY(0); }}
  45% {{ transform: translateY(2.5px); }}
}}
@keyframes copy-pop {{
  0% {{ transform: scale(0.92); }}
  50% {{ transform: scale(1.04); }}
  100% {{ transform: scale(1); }}
}}
@keyframes lb-zoom-in {{
  from {{ opacity: 0; transform: scale(0.94); }}
  to {{ opacity: 1; transform: scale(1); }}
}}
@keyframes lb-slide-left {{
  from {{ opacity: 0; transform: translateX(-18px); }}
  to {{ opacity: 1; transform: translateX(0); }}
}}
@keyframes lb-slide-right {{
  from {{ opacity: 0; transform: translateX(18px); }}
  to {{ opacity: 1; transform: translateX(0); }}
}}
@property --vt-p {{
  syntax: "<number>";
  inherits: true;
  initial-value: 0;
}}
.vt-wave {{
  display: none;
  position: fixed;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 95;
  image-rendering: pixelated;
}}
html[data-vt-wave="on"] .vt-wave {{
  display: block;
  view-transition-name: vt-wave;
}}
html[data-vt-wave="fallback"] .vt-wave {{
  display: block;
}}
::view-transition,
::view-transition-group(*),
::view-transition-image-pair(*),
::view-transition-old(*),
::view-transition-new(*) {{
  pointer-events: none !important;
}}
::view-transition-group(root) {{
  animation: none;
}}
::view-transition-old(root),
::view-transition-new(root) {{
  animation: none;
  mix-blend-mode: normal;
}}
::view-transition-old(root) {{ z-index: 1; }}
::view-transition-new(root) {{ z-index: 2; }}
::view-transition-group(vt-wave) {{
  z-index: 10;
  animation: none;
  pointer-events: none;
}}
::view-transition-old(vt-wave) {{ display: none; }}
::view-transition-new(vt-wave) {{
  animation: none;
  mix-blend-mode: normal;
}}
@keyframes vt-root-reveal {{
  from {{ clip-path: circle(0px at var(--vt-x, 50%) var(--vt-y, 50%)); }}
  to {{ clip-path: circle(calc(var(--vt-r, 150vmax) * 1.18) at var(--vt-x, 50%) var(--vt-y, 50%)); }}
}}
@keyframes vt-wave-sweep {{
  from {{ --vt-p: 0; opacity: 0.92; }}
  3% {{ opacity: 1; }}
  86% {{ opacity: 1; }}
  to {{ --vt-p: 1.18; opacity: 0; }}
}}
@keyframes vt-reactor-hold {{
  from {{ opacity: 1; }}
  to {{ opacity: 1; }}
}}
@keyframes vt-retract-hold {{
  from {{ opacity: 1; }}
  to {{ opacity: 1; }}
}}
html[data-vt-dir="to-pixel"]::view-transition-new(root) {{
  animation: none;
  clip-path: circle(0px at var(--vt-x, 50%) var(--vt-y, 50%));
}}
html[data-vt-dir="to-pixel"]::view-transition-new(vt-wave) {{
  animation: vt-reactor-hold 1730ms linear both;
  -webkit-mask-image: none;
  mask-image: none;
}}
html[data-vt-dir="to-mira"]::view-transition-old(root) {{
  z-index: 2;
  animation: none;
  clip-path: circle(calc(var(--vt-r, 150vmax) * 1.55) at var(--vt-x, 50%) var(--vt-y, 50%));
}}
html[data-vt-dir="to-mira"]::view-transition-new(root) {{
  z-index: 1;
  animation: none;
  clip-path: none;
}}
html[data-vt-dir="to-mira"]::view-transition-new(vt-wave) {{
  animation: vt-retract-hold 1630ms linear both;
  -webkit-mask-image: none;
  mask-image: none;
}}
html[data-vt-dir="to-dark"]::view-transition-new(root),
html[data-vt-dir="to-light"]::view-transition-new(root) {{
  animation: vt-root-reveal 740ms cubic-bezier(0.42, 0, 0.2, 1) 60ms both;
}}
html[data-vt-dir="to-dark"]::view-transition-new(vt-wave),
html[data-vt-dir="to-light"]::view-transition-new(vt-wave) {{
  animation: vt-wave-sweep 740ms cubic-bezier(0.42, 0, 0.2, 1) 60ms both;
  -webkit-mask-image: radial-gradient(circle at var(--vt-x, 50%) var(--vt-y, 50%), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) - 108px), rgba(0, 0, 0, 0.46) calc(var(--vt-p) * var(--vt-r, 150vmax) - 82px), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) - 58px), rgba(0, 0, 0, 0.55) calc(var(--vt-p) * var(--vt-r, 150vmax) - 34px), #000 calc(var(--vt-p) * var(--vt-r, 150vmax) - 12px), #000 calc(var(--vt-p) * var(--vt-r, 150vmax) + 8px), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) + 22px));
  mask-image: radial-gradient(circle at var(--vt-x, 50%) var(--vt-y, 50%), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) - 108px), rgba(0, 0, 0, 0.46) calc(var(--vt-p) * var(--vt-r, 150vmax) - 82px), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) - 58px), rgba(0, 0, 0, 0.55) calc(var(--vt-p) * var(--vt-r, 150vmax) - 34px), #000 calc(var(--vt-p) * var(--vt-r, 150vmax) - 12px), #000 calc(var(--vt-p) * var(--vt-r, 150vmax) + 8px), transparent calc(var(--vt-p) * var(--vt-r, 150vmax) + 22px));
}}
html[data-vt-dir="to-dark"] .theme-coin-btn,
html[data-vt-dir="to-light"] .theme-coin-btn {{
  view-transition-name: theme-coin;
}}
html[data-vt-dir="to-dark"] .theme-coin-rotor,
html[data-vt-dir="to-light"] .theme-coin-rotor,
html[data-vt-dir="to-dark"] .theme-coin-btn:hover .theme-coin-rotor,
html[data-vt-dir="to-light"] .theme-coin-btn:hover .theme-coin-rotor {{
  transition: none !important;
}}
html[data-vt-dir="to-dark"]:not(.dark) .theme-coin-rotor,
html[data-vt-dir="to-light"]:not(.dark) .theme-coin-rotor {{
  transform: rotateY(0deg) !important;
}}
html.dark[data-vt-dir="to-dark"] .theme-coin-rotor,
html.dark[data-vt-dir="to-light"] .theme-coin-rotor {{
  transform: rotateY(180deg) !important;
}}
::view-transition-group(theme-coin) {{
  z-index: 20;
  animation: none;
}}
::view-transition-image-pair(theme-coin) {{
  isolation: auto;
}}
@keyframes vt-coin-old-flip {{
  0% {{ transform: perspective(480px) rotateY(0deg); opacity: 1; filter: brightness(1); }}
  48% {{ transform: perspective(480px) rotateY(88deg); opacity: 1; filter: brightness(1.14); }}
  50% {{ transform: perspective(480px) rotateY(90deg); opacity: 0; filter: brightness(1.14); }}
  100% {{ transform: perspective(480px) rotateY(180deg); opacity: 0; filter: brightness(1); }}
}}
@keyframes vt-coin-new-flip {{
  0% {{ transform: perspective(480px) rotateY(-180deg); opacity: 0; filter: brightness(1); }}
  50% {{ transform: perspective(480px) rotateY(-90deg); opacity: 0; filter: brightness(1.14); }}
  52% {{ transform: perspective(480px) rotateY(-88deg); opacity: 1; filter: brightness(1.14); }}
  100% {{ transform: perspective(480px) rotateY(0deg); opacity: 1; filter: brightness(1); }}
}}
::view-transition-old(theme-coin) {{
  animation: vt-coin-old-flip 460ms cubic-bezier(0.4, 0, 0.2, 1) both;
  backface-visibility: hidden;
  mix-blend-mode: normal;
}}
html[data-vt-dir="to-pixel"] .style-btn,
html[data-vt-dir="to-mira"] .style-btn {{
  view-transition-name: style-btn;
  transform: none !important;
  transition: none !important;
}}
::view-transition-group(style-btn) {{
  z-index: 20;
  animation: none;
}}
::view-transition-old(style-btn) {{ display: none; }}
::view-transition-new(style-btn) {{
  animation: none;
  mix-blend-mode: normal;
}}
::view-transition-new(theme-coin) {{
  animation: vt-coin-new-flip 460ms cubic-bezier(0.4, 0, 0.2, 1) both;
  backface-visibility: hidden;
  mix-blend-mode: normal;
}}

html.theme-switching body,
html.theme-switching .topbar,
html.theme-switching .msg-user-card,
html.theme-switching .code-block,
html.theme-switching .table-wrap,
html.theme-switching .md-alert,
html.theme-switching .visual-card,
html.theme-switching .question-card,
html.theme-switching .activity-item,
html.theme-switching .minimap-popover,
html.theme-switching .mobile-turn-nav,
html.theme-switching .toc-drawer,
html.theme-switching .toc-item {{
  transition: background-color 240ms ease, color 240ms ease, border-color 240ms ease;
}}

[data-reveal="pending"] {{
  opacity: 0;
  transform: translateY(14px);
}}
[data-reveal="done"] {{
  opacity: 1;
  transform: translateY(0);
  transition: opacity 420ms var(--ease-out-expo), transform 420ms var(--ease-out-expo);
}}

/* Borderless-to-frosted top bar */
.topbar {{
  position: sticky;
  top: 0;
  z-index: 30;
  height: 56px;
  background: transparent;
  border-bottom: 1px solid transparent;
  transition: background-color 180ms cubic-bezier(0.22, 1, 0.36, 1), border-color 180ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.topbar[data-scrolled="true"] {{
  background: color-mix(in srgb, var(--bg) 88%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border-bottom-color: var(--border);
}}
.topbar-inner {{
  max-width: 1068px;
  height: 100%;
  margin: 0 auto;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}}
.top-left {{
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 10px;
}}
.brand-wrap {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  color: var(--fg);
  text-decoration: none;
}}
.brand-logo {{
  color: var(--accent);
  flex-shrink: 0;
  transition: transform 240ms var(--ease-spring);
}}
.brand-wrap:hover .brand-logo {{
  transform: rotate(-10deg) scale(1.08);
}}
.brand-wordmark {{
  font-size: 1rem;
  font-weight: 650;
  letter-spacing: -0.025em;
  line-height: 1;
  white-space: nowrap;
}}
.topbar-sep {{
  color: var(--muted-fg);
  opacity: 0;
  transform: translateY(2px);
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1), transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
  flex-shrink: 0;
}}
.topbar-doc-title {{
  min-width: 0;
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--muted-fg);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  opacity: 0;
  transform: translateY(2px);
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1), transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.topbar[data-scrolled="true"] .topbar-sep,
.topbar[data-scrolled="true"] .topbar-doc-title {{
  opacity: 1;
  transform: translateY(0);
}}
.top-actions {{
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 10px;
}}
.ghost-btn {{
  appearance: none;
  border: 1px solid var(--border);
  background: var(--card);
  color: var(--fg);
  border-radius: 8px;
  height: 32px;
  padding: 0 10px;
  font-size: var(--text-sm);
  font-family: inherit;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  transition: background-color 160ms cubic-bezier(0.22, 1, 0.36, 1), border-color 160ms cubic-bezier(0.22, 1, 0.36, 1), color 160ms cubic-bezier(0.22, 1, 0.36, 1), transform 120ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.icon-btn {{
  width: 32px;
  height: 32px;
  padding: 0;
  justify-content: center;
  border-radius: 9px;
}}
.style-px-icon {{
  --st-cell: 6px;
  --st-gap: 2px;
  --st-expand-scale: 1.2857;
  display: grid;
  grid-template-columns: repeat(2, var(--st-cell));
  grid-template-rows: repeat(2, var(--st-cell));
  gap: var(--st-gap);
  width: calc(var(--st-cell) * 2 + var(--st-gap));
  height: calc(var(--st-cell) * 2 + var(--st-gap));
  flex-shrink: 0;
  pointer-events: none;
  transform-origin: center center;
}}
@media (max-width: 899px) {{
  .style-px-icon {{
    --st-cell: 6px;
    --st-expand-scale: 1.1429;
  }}
}}
@media (max-width: 640px) {{
  .style-px-icon {{
    --st-cell: 5px;
    --st-expand-scale: 1.1667;
  }}
}}
html[data-vt-dir="to-pixel"] .style-px-icon,
html[data-vt-dir="to-mira"] .style-px-icon {{
  --st-cell: 8px;
}}
@media (max-width: 899px) {{
  html[data-vt-dir="to-pixel"] .style-px-icon,
  html[data-vt-dir="to-mira"] .style-px-icon {{
    --st-cell: 7px;
  }}
}}
@media (max-width: 640px) {{
  html[data-vt-dir="to-pixel"] .style-px-icon,
  html[data-vt-dir="to-mira"] .style-px-icon {{
    --st-cell: 6px;
  }}
}}
@media (min-width: 1600px) {{
  .style-px-icon {{
    --st-expand-scale: 1.5714;
  }}
  html[data-vt-dir="to-pixel"] .style-px-icon,
  html[data-vt-dir="to-mira"] .style-px-icon {{
    --st-cell: 10px;
  }}
}}
.st-sq {{
  display: block;
  box-sizing: border-box;
  width: var(--st-cell);
  height: var(--st-cell);
  border-radius: 2px;
  border: 1.5px solid currentColor;
  background: transparent;
  transform-origin: center center;
  transition: border-radius 220ms ease, background-color 220ms ease, border-color 220ms ease;
}}
@keyframes style-icon-shrink {{
  0% {{ transform: scale(var(--st-expand-scale, 1.2857)); }}
  100% {{ transform: scale(1); }}
}}
.style-btn.is-shrinking .style-px-icon {{
  animation: style-icon-shrink 320ms cubic-bezier(0.22, 1, 0.36, 1) both;
}}
html[data-style="pixel"] .style-btn.is-shrinking .style-px-icon {{
  animation: style-icon-shrink 280ms cubic-bezier(0.2, 0.9, 0.25, 1) both;
}}
.ghost-btn:hover {{
  background: var(--surface);
  border-color: var(--border-strong);
}}
.ghost-btn.is-pressed {{
  transform: scale(0.95);
}}
.icon-pixel {{ display: none; }}
html[data-style="pixel"] .icon-modern {{ display: none; }}
html[data-style="pixel"] .icon-pixel {{ display: inline-block; }}
.share-btn .icon-check,
.copy-btn .icon-check,
html[data-style="pixel"] .share-btn .icon-check.icon-pixel,
html[data-style="pixel"] .copy-btn .icon-check.icon-pixel {{ display: none; }}
.share-btn[data-copied="true"] .icon-share,
.copy-btn[data-copied="true"] .icon-copy {{ display: none !important; }}
html:not([data-style="pixel"]) .share-btn[data-copied="true"] .icon-check.icon-modern,
html:not([data-style="pixel"]) .copy-btn[data-copied="true"] .icon-check.icon-modern {{ display: inline-block; }}
html[data-style="pixel"] .share-btn[data-copied="true"] .icon-check.icon-pixel,
html[data-style="pixel"] .copy-btn[data-copied="true"] .icon-check.icon-pixel {{ display: inline-block; }}
.share-btn[data-copied="true"] {{
  color: var(--accent);
  background: var(--accent-soft);
  border-color: var(--accent);
  animation: copy-pop 260ms var(--ease-spring);
}}
.share-toast {{
  position: fixed;
  left: 50%;
  top: 68px;
  z-index: 55;
  max-width: calc(100vw - 32px);
  background: var(--fg);
  color: var(--bg);
  padding: 7px 14px;
  border-radius: 999px;
  font-size: var(--text-sm);
  font-weight: 500;
  box-shadow: var(--shadow-popover);
  pointer-events: none;
  opacity: 0;
  transform: translate3d(-50%, -8px, 0) scale(0.96);
  transition: opacity 180ms var(--ease-smooth), transform 220ms var(--ease-out-expo);
}}
.share-toast.open {{
  opacity: 1;
  transform: translate3d(-50%, 0, 0) scale(1);
}}
.haptic-offscreen {{
  position: fixed;
  left: -9999px;
  top: 0;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
  overflow: hidden;
}}
.haptic-host {{
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}}
.ios-haptic-overlay {{
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
  opacity: 0;
  cursor: pointer;
  z-index: 2;
  appearance: auto;
  -webkit-tap-highlight-color: transparent;
}}
.ios-haptic-overlay:disabled {{
  pointer-events: none;
  cursor: default;
}}
@keyframes coin-flip-to-dark {{
  0% {{ transform: rotateY(0deg); filter: brightness(1); }}
  50% {{ transform: rotateY(90deg); filter: brightness(1.14); }}
  100% {{ transform: rotateY(180deg); filter: brightness(1); }}
}}
@keyframes coin-flip-to-light {{
  0% {{ transform: rotateY(180deg); filter: brightness(1); }}
  50% {{ transform: rotateY(270deg); filter: brightness(1.14); }}
  100% {{ transform: rotateY(360deg); filter: brightness(1); }}
}}
.theme-coin-btn {{
  position: relative;
  appearance: none;
  border: 0;
  background: transparent;
  padding: 0;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  cursor: pointer;
  perspective: 480px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  -webkit-tap-highlight-color: transparent;
}}
.coin-shadow {{
  display: none;
}}
.theme-coin-rotor {{
  position: relative;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  transform-style: preserve-3d;
  -webkit-transform-style: preserve-3d;
  transform: rotateY(0deg);
  transition: transform 200ms cubic-bezier(0.22, 1, 0.36, 1);
  will-change: transform;
}}
html.dark .theme-coin-rotor {{
  transform: rotateY(180deg);
}}
.theme-coin-btn:hover .theme-coin-rotor {{
  transform: rotateY(12deg);
}}
html.dark .theme-coin-btn:hover .theme-coin-rotor {{
  transform: rotateY(168deg);
}}
.theme-coin-btn:active .theme-coin-rotor,
.theme-coin-btn.is-pressed .theme-coin-rotor {{
  transform: rotateY(0deg) scale(0.96);
}}
html.dark .theme-coin-btn:active .theme-coin-rotor,
html.dark .theme-coin-btn.is-pressed .theme-coin-rotor {{
  transform: rotateY(180deg) scale(0.96);
}}
.theme-coin-btn.is-flipping-dark .theme-coin-rotor {{
  animation: coin-flip-to-dark 460ms cubic-bezier(0.4, 0, 0.2, 1) both;
}}
.theme-coin-btn.is-flipping-light .theme-coin-rotor {{
  animation: coin-flip-to-light 460ms cubic-bezier(0.4, 0, 0.2, 1) both;
}}
.coin-edge {{
  position: absolute;
  inset: 1px;
  border-radius: inherit;
  background: linear-gradient(135deg, #d7b261 0%, #7d96c8 100%);
  transform: translateZ(0);
  pointer-events: none;
}}
.coin-face {{
  position: absolute;
  inset: 0;
  border-radius: inherit;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
}}
.coin-front {{
  background: linear-gradient(145deg, #fffdf7 0%, #f5e8c8 100%);
  color: #b45309;
  border: 1.5px solid #d4b06a;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.92),
    inset 0 0 0 2px rgba(212, 176, 106, 0.22),
    0 2px 6px -2px rgba(138, 86, 16, 0.28);
  transform: translateZ(1.6px);
}}
.coin-back {{
  background: linear-gradient(145deg, #27324b 0%, #141926 100%);
  color: #dbeafe;
  border: 1.5px solid #5979b8;
  box-shadow:
    inset 0 1px 0 rgba(186, 212, 255, 0.26),
    inset 0 0 0 2px rgba(108, 155, 242, 0.20),
    0 2px 8px -2px rgba(0, 0, 0, 0.55);
  transform: rotateY(180deg) translateZ(1.6px);
}}
.read-progress {{
  position: absolute;
  left: 0;
  right: 0;
  bottom: -1px;
  height: 2px;
  pointer-events: none;
  overflow: hidden;
}}
.read-progress-bar {{
  width: 100%;
  height: 100%;
  background: linear-gradient(90deg, var(--accent) 0%, var(--accent) 76%, var(--violet) 90%, var(--coral) 100%);
  transform-origin: left center;
  transform: scaleX(var(--read-pct, 0));
  opacity: 0;
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.topbar[data-scrolled="true"] .read-progress-bar {{ opacity: 0.9; }}

/* Symmetrical centered single reading column */
.page-shell {{
  max-width: 1000px;
  margin: 0 auto;
  padding: 20px 24px 96px;
}}
@media (min-width: 1024px) {{
  .page-shell {{
    max-width: min(1000px, calc(100vw - 168px));
  }}
}}
.main-col {{ min-width: 0; }}

.doc-header {{
  position: relative;
  padding: 16px 0 26px;
  margin-bottom: 26px;
  border-bottom: 1px solid var(--border);
}}
.doc-header::after {{
  content: "";
  position: absolute;
  left: 0;
  bottom: -1px;
  width: 72px;
  height: 2px;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--accent) 0 46%, var(--coral) 46% 74%, var(--violet) 74% 100%);
  transform-origin: left center;
  animation: accent-sweep 520ms var(--ease-out-expo) 110ms both;
}}
.doc-header h1 {{
  margin: 0 0 12px;
  font-size: clamp(1.75rem, 3.2vw, 2.35rem);
  font-weight: 600;
  line-height: 1.2;
  letter-spacing: -0.035em;
  color: var(--fg);
  overflow-wrap: anywhere;
  animation: doc-enter 420ms var(--ease-out-expo) both;
}}
.doc-meta {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
  animation: doc-enter 420ms var(--ease-out-expo) 55ms both;
}}
.mira-accent-chip {{
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 5px;
  background: var(--accent);
  color: var(--accent-fg);
  font-size: var(--text-sm);
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.01em;
}}

.stream {{
  display: flex;
  flex-direction: column;
  gap: 24px;
}}
.exchange-sep {{
  border: 0;
  border-top: 1px solid var(--border);
  margin: 4px 0;
}}

.msg-user-wrap,
.msg-assistant {{
  content-visibility: auto;
  contain-intrinsic-block-size: auto 260px;
}}
html.cv-jumping {{
  overflow-anchor: none;
}}
.toc-drawer:not(.open) .toc-list {{
  content-visibility: hidden;
}}

/* User message: Mira soft cobalt tint rounded bubble, no inner boxes */
.msg-user-wrap {{
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 6px;
  scroll-margin-top: 76px;
}}
.msg-user-card {{
  max-width: min(760px, 88%);
  background: var(--user-bubble-bg);
  border: 1px solid var(--user-bubble-border);
  border-radius: 16px;
  padding: 13px 18px;
}}
.msg-user-wrap.just-jumped .msg-user-card {{
  animation: turn-arrive 920ms var(--ease-out-expo);
}}
.msg-user-time {{
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
  padding-right: 4px;
}}

/* Assistant message: full reading column directly on warm dot-grid canvas */
.msg-assistant {{
  padding: 2px 0 4px;
}}
.msg-asst-meta {{
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 10px;
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
}}
.msg-asst-meta .orca-mark {{
  color: var(--accent);
  flex-shrink: 0;
}}
.asst-name {{
  font-weight: 600;
  color: var(--fg);
}}
.asst-provider, .turn-time {{ color: var(--muted-fg); }}

/* Editorial prose aligned cleanly with full reading column */
.md-prose > :first-child {{ margin-top: 0; }}
.md-prose > :last-child {{ margin-bottom: 0; }}
.md-prose p, .md-prose ul, .md-prose ol, .md-prose blockquote {{
  font-size: var(--text-body);
  line-height: 1.72;
}}
.md-prose p {{ margin: 0 0 14px; }}
.md-prose h1, .md-prose h2 {{
  margin: 24px 0 10px;
  font-size: var(--text-heading);
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.02em;
  color: var(--fg);
}}
.md-prose h2 {{
  padding-bottom: 6px;
  border-bottom: 1px solid var(--border);
}}
.md-prose h3, .md-prose h4, .md-prose h5, .md-prose h6 {{
  margin: 18px 0 8px;
  font-size: var(--text-body);
  font-weight: 600;
  line-height: 1.45;
  color: var(--fg);
}}
.md-prose h4, .md-prose h5, .md-prose h6 {{ color: var(--muted-fg); }}
.md-prose ul, .md-prose ol {{
  margin: 6px 0 14px;
  padding-left: 22px;
}}
.md-prose li {{ margin: 4px 0; }}
.md-prose li.task-item {{
  list-style: none;
  margin-left: -18px;
  display: flex;
  gap: 8px;
  align-items: flex-start;
}}
.md-prose a {{
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
  text-decoration-thickness: 1px;
  word-break: break-word;
  transition: opacity 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.md-prose a:hover {{ opacity: 0.78; }}
.md-prose code {{
  font-family: var(--font-mono);
  font-size: 0.875em;
  background: var(--inline-code-bg);
  padding: 1.5px 5px;
  border-radius: 5px;
  overflow-wrap: anywhere;
}}
.md-prose blockquote {{
  margin: 12px 0 16px;
  padding: 2px 0 2px 14px;
  border-left: 2px solid var(--border-strong);
  color: var(--muted-fg);
}}
.md-prose hr {{
  border: 0;
  border-top: 1px solid var(--border);
  margin: 20px 0;
}}

/* Elevated code blocks on pure card surface */
.code-block {{
  margin: 14px 0 18px;
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
  background: var(--card);
  box-shadow: var(--shadow-card);
  transition: border-color 180ms var(--ease-smooth);
}}
.code-block:hover {{
  border-color: var(--border-strong);
}}
.code-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 12px;
  background: var(--code-head);
  border-bottom: 1px solid var(--border);
  font-size: var(--text-sm);
  color: var(--muted-fg);
}}
.code-lang {{
  text-transform: lowercase;
  font-family: var(--font-mono);
}}
.copy-btn {{
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--muted-fg);
  font-size: var(--text-sm);
  font-family: inherit;
  padding: 2px 7px;
  border-radius: 6px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  transition: background-color 150ms cubic-bezier(0.22, 1, 0.36, 1), color 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.copy-btn:hover {{
  background: var(--card);
  color: var(--fg);
}}
.copy-btn[data-copied="true"] {{
  color: var(--accent);
  background: var(--accent-soft);
  animation: copy-pop 260ms var(--ease-spring);
}}
.code-block pre {{
  margin: 0;
  padding: 13px 16px;
  overflow-x: auto;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  line-height: 1.58;
}}
.code-block pre code {{
  background: none;
  padding: 0;
  font-size: inherit;
  overflow-wrap: normal;
}}
.hl-kw {{ color: var(--hl-kw); font-weight: 500; }}
.hl-str {{ color: var(--hl-str); }}
.hl-num {{ color: var(--hl-num); }}
.hl-com {{ color: var(--hl-com); font-style: italic; }}

/* Crisp elevated white/charcoal tables */
.table-wrap {{
  margin: 14px 0 18px;
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: var(--shadow-card);
}}
.table-wrap table {{
  width: 100%;
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}}
.table-wrap th {{
  padding: 8px 11px;
  font-size: 0.78125rem;
  font-weight: 600;
  line-height: 1.38;
  color: var(--muted-fg);
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  vertical-align: bottom;
  white-space: normal;
  text-wrap: balance;
}}
.table-wrap th.th-short {{ white-space: nowrap; }}
.table-wrap th code,
.table-wrap td code {{
  font-size: 0.9em;
  padding: 1px 4px;
  white-space: nowrap;
  overflow-wrap: normal;
  word-break: normal;
}}
.table-wrap td {{
  padding: 8px 11px;
  font-size: 0.84375rem;
  line-height: 1.55;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
  overflow-wrap: break-word;
  word-break: normal;
}}
.table-wrap tbody tr:hover td {{
  background: color-mix(in srgb, var(--surface-subtle) 65%, transparent);
}}
.table-wrap tbody tr:last-child td {{ border-bottom: 0; }}

/* GFM alerts: accent stripe on clean card */
.md-alert {{
  margin: 14px 0 16px;
  padding: 10px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  background: var(--card);
}}
.md-alert-note {{ border-left-color: var(--accent); }}
.md-alert-tip {{ border-left-color: #1f7a53; }}
.md-alert-important {{ border-left-color: var(--violet); }}
.md-alert-warning {{ border-left-color: #d97706; }}
.md-alert-caution {{ border-left-color: var(--coral); }}
.md-alert-title {{
  font-size: var(--text-sm);
  font-weight: 650;
  margin-bottom: 4px;
  color: var(--fg);
}}

.orca-item-pill {{
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--accent);
}}

/* Codex's process gallery uses the same lightbox and theme as message images. */
.codex-log {{
  color: var(--muted-fg); font-size: var(--text-sm); line-height: 1.7;
  min-width: 0; margin: -10px 0 0; font-variant-numeric: tabular-nums;
}}
.codex-log summary {{ cursor: pointer; }}
.codex-log ol {{ max-height: 15rem; overflow: auto; }}
.codex-log .codex-toggle {{
  cursor: pointer; width: 100%; display: flex; justify-content: space-between;
  padding: 10px 0 4px; background: none; color: inherit; border: 0; font: inherit;
}}
.codex-toggle span {{ color: var(--accent); }}
.codex-pics .img-grid {{
  display: grid; gap: 8px; margin: 0; padding: 4px 1px 8px;
  grid-template-columns: none; grid-auto-flow: column; grid-auto-columns: clamp(108px,17%,152px);
  overflow-x: auto; scrollbar-width: thin; scrollbar-color: var(--border-strong) transparent;
}}
.codex-pics .img-grid .img-tile img {{ width: 100%; height: 100%; object-fit: cover; }}
.codex-pics .img-grid .img-tile {{ aspect-ratio: 1.5; width: 100%; border-radius: 8px; }}
.codex-pics .codex-toggle[aria-expanded="true"] + .img-grid {{
  grid-auto-flow: row; grid-template-columns: repeat(auto-fit,minmax(min(156px,46%),1fr));
}}
.codex-pics .codex-toggle[aria-expanded="true"] + .img-grid .img-tile img {{ object-fit: contain; }}

/* Images: tight natural aspect ratio, zero white sidebars */
.img-grid {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
  align-items: flex-start;
}}
.img-tile {{
  position: relative;
  display: block;
  font-size: 0;
  line-height: 0;
  padding: 0;
  border: 1px solid var(--border);
  background: transparent;
  width: fit-content;
  max-width: 100%;
  border-radius: 10px;
  overflow: hidden;
  cursor: zoom-in;
  transition: transform 200ms var(--ease-out-expo), box-shadow 200ms var(--ease-out-expo), border-color 180ms var(--ease-smooth);
}}
.img-tile:hover {{
  transform: translateY(-2px) scale(1.01);
  border-color: var(--border-strong);
  box-shadow: var(--shadow-card);
}}
.img-zoom-hint {{
  position: absolute;
  right: 8px;
  bottom: 8px;
  width: 26px;
  height: 26px;
  border-radius: 999px;
  background: rgba(22, 24, 26, 0.72);
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  opacity: 0;
  transform: translateY(3px) scale(0.9);
  pointer-events: none;
  transition: opacity 160ms var(--ease-smooth), transform 180ms var(--ease-spring);
}}
.img-tile:hover .img-zoom-hint,
.img-tile:focus-visible .img-zoom-hint {{
  opacity: 1;
  transform: translateY(0) scale(1);
}}
.img-tile img {{
  display: block;
  max-width: 100%;
  max-height: 440px;
  width: auto;
  height: auto;
}}
.img-grid.two .img-tile img,
.img-grid.many .img-tile img {{
  max-height: 260px;
}}
.inline-img {{
  display: block;
  max-width: 100%;
  max-height: 440px;
  width: auto;
  height: auto;
  border-radius: 10px;
  border: 1px solid var(--border);
  margin: 12px 0;
  cursor: zoom-in;
}}

/* Inline ::orca-visual card with crisp Mira offset accent shadow */
.visual-card {{
  margin: 14px 0 18px;
  border: 1.5px solid var(--border-strong);
  border-radius: 12px;
  overflow: hidden;
  background: var(--card);
  box-shadow: var(--shadow-mira-offset);
  transition: transform 200ms var(--ease-out-expo), box-shadow 200ms var(--ease-out-expo);
}}
.visual-card:hover {{
  transform: translate(-1.5px, -1.5px);
  box-shadow: 4px 4px 0 var(--accent);
}}
.visual-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px;
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  font-size: var(--text-sm);
}}
.visual-title {{ font-weight: 600; color: var(--fg); }}
.visual-open {{ font-size: var(--text-sm); color: var(--accent); text-decoration: none; }}
.visual-open:hover {{ text-decoration: underline; }}
.visual-frame {{
  width: 100%;
  min-height: 240px;
  border: 0;
  display: block;
  background: var(--bg);
}}

/* Question & activity blocks */
.question-card {{
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  padding: 10px 14px;
  background: var(--card);
  border-radius: 8px;
}}
.q-badge {{
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--muted-fg);
  margin-bottom: 6px;
}}
.q-row + .q-row {{ margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border); }}
.q-title {{ font-weight: 600; margin-bottom: 4px; }}
.q-ans {{ font-size: var(--text-sm); color: var(--muted-fg); }}
.q-answer-pill {{
  display: inline-block;
  margin-right: 8px;
  font-weight: 600;
  color: var(--fg);
}}

.activity-group {{
  display: flex;
  flex-direction: column;
  gap: 6px;
}}
.activity-item {{
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--card);
  padding: 7px 12px;
  font-size: var(--text-sm);
}}
.activity-item summary {{
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 8px;
  list-style: none;
}}
.activity-item summary::-webkit-details-marker {{ display: none; }}
.act-tag {{
  flex-shrink: 0;
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--fg);
}}
.act-summary {{
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted-fg);
}}
.act-exit {{
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  color: var(--muted-fg);
}}
.act-body {{ margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border); }}
.act-pre {{
  margin: 6px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-subtle);
  overflow-x: auto;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
}}

.context-divider {{
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--muted-fg);
  font-size: var(--text-sm);
  margin: 8px 0;
}}
.context-divider::before, .context-divider::after {{
  content: "";
  flex: 1;
  border-top: 1px dashed var(--border);
}}

/* ChatGPT-style Left Tick-Bar Minimap TOC + Hover Preview Popover (Desktop >= 1024px) */
.minimap-rail {{
  position: fixed;
  left: 22px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 35;
}}
.minimap-rail[hidden] {{ display: none; }}
.minimap-ticks {{
  display: flex;
  flex-direction: column;
  max-height: 64vh;
  overflow-y: auto;
  scrollbar-width: none;
  padding: 6px 0;
}}
.minimap-ticks::-webkit-scrollbar {{ display: none; }}
.minimap-tick {{
  appearance: none;
  border: 0;
  background: transparent;
  width: 44px;
  height: 14px;
  padding: 0 8px 0 0;
  margin: 0;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  cursor: pointer;
  flex-shrink: 0;
}}
.tick-bar {{
  display: block;
  height: 2px;
  width: 10px;
  border-radius: 999px;
  background: var(--tick-d3);
  transition: width 150ms cubic-bezier(0.22, 1, 0.36, 1), background-color 150ms cubic-bezier(0.22, 1, 0.36, 1), height 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.minimap-tick[data-dist="0"] .tick-bar {{
  width: 26px;
  height: 2.5px;
  background: var(--fg);
}}
.minimap-tick[data-dist="1"] .tick-bar {{
  width: 19px;
  background: var(--tick-d1);
}}
.minimap-tick[data-dist="2"] .tick-bar {{
  width: 14px;
  background: var(--tick-d2);
}}
.minimap-tick[data-dist="3"] .tick-bar {{
  width: 10px;
  background: var(--tick-d3);
}}
.minimap-tick[data-bookmarked="true"] .tick-bar {{
  background: var(--accent);
}}

.minimap-popover {{
  position: fixed;
  left: 70px;
  top: 0;
  width: 340px;
  max-width: calc(100vw - 88px);
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 16px;
  box-shadow: var(--shadow-popover);
  padding: 16px 18px;
  z-index: 36;
  cursor: pointer;
  opacity: 0;
  pointer-events: none;
  transform: translate3d(-8px, var(--pop-y, 200px), 0) scale(0.97);
  transition: opacity 180ms var(--ease-smooth), transform 220ms var(--ease-out-expo);
}}
.minimap-popover.no-glide {{
  transition: none !important;
}}
.minimap-popover::before {{
  content: "";
  position: absolute;
  top: -10px;
  bottom: -10px;
  left: -12px;
  width: 16px;
}}
.minimap-popover[data-open="true"] {{
  opacity: 1;
  pointer-events: auto;
  transform: translate3d(0, var(--pop-y, 200px), 0) scale(1);
}}
.minimap-pop-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}}
.minimap-pop-title {{
  min-width: 0;
  flex: 1;
  font-size: 0.9375rem;
  font-weight: 600;
  line-height: 1.4;
  color: var(--fg);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}}
.minimap-pop-bm {{
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--muted-fg);
  width: 28px;
  height: 28px;
  border-radius: 8px;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color 140ms cubic-bezier(0.22, 1, 0.36, 1), color 140ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.minimap-pop-bm:hover {{
  background: var(--surface);
  color: var(--fg);
}}
.minimap-pop-bm[aria-pressed="true"] {{
  color: var(--accent);
}}
.minimap-pop-bm[aria-pressed="true"] svg {{
  fill: currentColor;
}}
.minimap-pop-bm.popping svg {{
  animation: bm-pop 340ms var(--ease-spring);
}}
.minimap-pop-excerpt {{
  font-size: 0.875rem;
  line-height: 1.55;
  color: var(--muted-fg);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
  margin-bottom: 12px;
  overflow-wrap: anywhere;
}}
.minimap-pop-foot {{
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
}}
.minimap-pop-icon {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}}

/* Mobile floating prev/next user-turn jump capsule */
.mobile-turn-nav {{
  display: none;
  position: fixed;
  right: 16px;
  bottom: calc(20px + env(safe-area-inset-bottom, 0px));
  z-index: 32;
  flex-direction: column;
  align-items: center;
  padding: 3px;
  gap: 2px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--card) 92%, transparent);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--border);
  box-shadow: var(--shadow-popover);
}}
.mobile-turn-nav[hidden] {{ display: none !important; }}
.mobile-turn-btn {{
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--fg);
  width: 40px;
  height: 40px;
  border-radius: 999px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  touch-action: manipulation;
  -webkit-tap-highlight-color: transparent;
  transition: background-color 140ms cubic-bezier(0.22, 1, 0.36, 1), color 140ms cubic-bezier(0.22, 1, 0.36, 1), transform 120ms cubic-bezier(0.22, 1, 0.36, 1), opacity 140ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.mobile-turn-btn:hover:not(:disabled) {{
  background: var(--surface);
  color: var(--accent);
}}
.mobile-turn-btn:active:not(:disabled),
.mobile-turn-btn.is-pressed:not(:disabled) {{
  background: var(--accent-soft);
  color: var(--accent);
  transform: scale(0.94);
}}
#mobile-prev-turn.nudging svg {{
  animation: nudge-up 260ms var(--ease-spring);
}}
#mobile-next-turn.nudging svg {{
  animation: nudge-down 260ms var(--ease-spring);
}}
.mobile-turn-btn:disabled {{
  opacity: 0.3;
  cursor: default;
  pointer-events: none;
}}
.mobile-turn-sep {{
  width: 18px;
  height: 1px;
  background: var(--border);
  flex-shrink: 0;
}}

/* Mobile/tablet TOC drawer */
#toc-toggle {{ display: none; }}
.toc-backdrop {{
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.38);
  z-index: 40;
  opacity: 0;
  pointer-events: none;
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.toc-backdrop.open {{
  opacity: 1;
  pointer-events: auto;
}}
.toc-drawer {{
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  width: min(360px, 90vw);
  background: var(--bg);
  border-left: 1px solid var(--border);
  z-index: 50;
  transform: translateX(100%);
  transition: transform 260ms var(--ease-out-expo);
  display: flex;
  flex-direction: column;
}}
.toc-drawer.open {{ transform: translateX(0); }}
.toc-head {{
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--text-body);
  font-weight: 600;
}}
.toc-list {{
  padding: 10px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}}
.toc-item {{
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--card);
  border: 1px solid var(--border);
  color: var(--fg);
  text-decoration: none;
  opacity: 0;
  transform: translateX(10px);
  transition: opacity 240ms var(--ease-out-expo), transform 240ms var(--ease-out-expo), background-color 150ms cubic-bezier(0.22, 1, 0.36, 1), border-color 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.toc-drawer.open .toc-item {{
  opacity: 1;
  transform: translateX(0);
}}
.toc-drawer.open .toc-item:nth-child(1) {{ transition-delay: 22ms; }}
.toc-drawer.open .toc-item:nth-child(2) {{ transition-delay: 44ms; }}
.toc-drawer.open .toc-item:nth-child(3) {{ transition-delay: 66ms; }}
.toc-drawer.open .toc-item:nth-child(4) {{ transition-delay: 88ms; }}
.toc-drawer.open .toc-item:nth-child(5) {{ transition-delay: 110ms; }}
.toc-drawer.open .toc-item:nth-child(6) {{ transition-delay: 132ms; }}
.toc-drawer.open .toc-item:nth-child(7) {{ transition-delay: 154ms; }}
.toc-drawer.open .toc-item:nth-child(8) {{ transition-delay: 176ms; }}
.toc-item:hover {{
  background: var(--surface);
  border-color: var(--border-strong);
}}
.toc-item-top {{
  display: flex;
  align-items: baseline;
  gap: 8px;
}}
.toc-num {{
  font-size: var(--text-sm);
  color: var(--accent);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}}
.toc-text {{
  min-width: 0;
  flex: 1;
  font-size: var(--text-sm);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}}
.toc-excerpt {{
  font-size: var(--text-sm);
  line-height: 1.48;
  color: var(--muted-fg);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}}
.toc-meta {{
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
}}
.toc-empty {{
  font-size: var(--text-sm);
  color: var(--muted-fg);
  padding: 6px 4px;
}}

/* Lightbox with counter & prev/next controls */
.lightbox {{
  position: fixed;
  inset: 0;
  z-index: 60;
  background: rgba(8, 9, 12, 0.88);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1), visibility 0s linear 180ms;
}}
.lightbox:not(.open) * {{
  pointer-events: none;
}}
.lightbox.open {{
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transition: opacity 180ms cubic-bezier(0.22, 1, 0.36, 1), visibility 0s;
}}
.lightbox-bar {{
  position: fixed;
  top: 16px;
  right: 20px;
  left: 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  pointer-events: none;
}}
.lightbox-counter {{
  pointer-events: auto;
  font-size: var(--text-sm);
  font-variant-numeric: tabular-nums;
  color: rgba(255, 255, 255, 0.85);
  background: rgba(255, 255, 255, 0.12);
  padding: 5px 12px;
  border-radius: 999px;
}}
.lightbox-close {{
  pointer-events: auto;
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  border: 0;
  border-radius: 999px;
  width: 36px;
  height: 36px;
  font-size: 20px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.lightbox-close:hover {{ background: rgba(255, 255, 255, 0.24); }}
.lightbox-nav {{
  position: fixed;
  top: 50%;
  transform: translateY(-50%);
  width: 42px;
  height: 42px;
  border: 0;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  font-size: 22px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color 150ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.lightbox-nav:hover {{ background: rgba(255, 255, 255, 0.26); }}
.lightbox-nav.prev {{ left: 18px; }}
.lightbox-nav.next {{ right: 18px; }}
.lightbox-nav[hidden] {{ display: none; }}
.lightbox img {{
  max-width: min(92vw, 1280px);
  max-height: 84vh;
  border-radius: 8px;
  object-fit: contain;
}}
.lightbox.open img {{
  animation: lb-zoom-in 240ms var(--ease-out-expo);
}}
.lightbox img.slide-left {{
  animation: lb-slide-left 220ms var(--ease-out-expo);
}}
.lightbox img.slide-right {{
  animation: lb-slide-right 220ms var(--ease-out-expo);
}}

.doc-footer {{
  margin-top: 48px;
  padding-top: 18px;
  border-top: 1px solid var(--border);
  font-size: var(--text-sm);
  color: var(--muted-fg);
  font-variant-numeric: tabular-nums;
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}}
.doc-footer-home {{
  color: inherit;
  text-decoration: none;
  border-bottom: 1px solid transparent;
  transition: color 160ms cubic-bezier(0.22, 1, 0.36, 1), border-color 160ms cubic-bezier(0.22, 1, 0.36, 1);
}}
.doc-footer-home:hover {{
  color: var(--fg);
  border-bottom-color: var(--border-strong);
}}
html[data-style="pixel"] .doc-footer-home:hover {{
  color: var(--accent);
  border-bottom: 2px dotted var(--accent);
}}

@media (max-width: 1023px) {{
  .minimap-rail, .minimap-popover {{ display: none !important; }}
  #toc-toggle {{ display: inline-flex; width: 72px; padding: 0; justify-content: center; }}
  .mobile-turn-nav {{
    display: flex;
    animation: doc-enter 360ms var(--ease-out-expo) both;
  }}
  .page-shell {{ padding: 16px 20px 112px; }}
}}
@media (max-width: 640px) {{
  .topbar-inner {{ padding: 0 14px; gap: 8px; }}
  .brand-wrap {{ gap: 6px; }}
  .brand-wordmark {{ font-size: 0.9375rem; }}
  .topbar-sep, .topbar-doc-title {{ display: none; }}
  .top-actions {{ gap: 6px; }}
  .ghost-btn {{ padding: 0 9px; gap: 5px; }}
  .ghost-btn.icon-btn {{ width: 32px; padding: 0; justify-content: center; }}
  #toc-toggle {{ width: 72px; padding: 0; }}
  .page-shell {{ padding: 12px 14px 108px; }}
  .doc-header {{ padding: 10px 0 20px; margin-bottom: 20px; }}
  .msg-user-card {{ max-width: 94%; padding: 11px 15px; }}
  .lightbox-nav {{ width: 36px; height: 36px; }}
}}
/* Boutique Notched Cartridge Pixel Skin overrides */
html[data-style="pixel"] {{
  --bg: #f6f3eb;
  --card: #fffdf8;
  --surface: #ebe6da;
  --surface-subtle: #f1ede3;
  --code-head: #ece7db;
  --px-dot: rgba(44, 49, 58, 0.095);
  --px-grid: rgba(44, 49, 58, 0.048);
  --px-border: #2c313a;
  --px-border-strong: #181b20;
  --px-border-soft: #c2bcb0;
  --px-bevel-hi: rgba(255, 255, 255, 0.85);
  --px-bevel-lo: rgba(44, 49, 58, 0.11);
  --px-drop: rgba(44, 49, 58, 0.18);
  --user-bubble-bg: #e8effc;
  --px-user-border: #335ec2;
  --px-user-hi: rgba(255, 255, 255, 0.72);
  --px-user-lo: rgba(42, 88, 192, 0.13);
  --px-user-drop: rgba(42, 88, 192, 0.20);
  --px-rail-cell: rgba(44, 49, 58, 0.14);
  --px-led-head: #ec6a52;
  --px-strong-fg: #102a6b;
  --px-font-display: "OrcaPixelDisplay", "OrcaPixelCJK", var(--font-sans);
  --px-font-ui: "OrcaPixelUI", "OrcaPixelCJK", var(--font-mono);
  --px-font-cjk: "OrcaPixelCJK", "OrcaPixelDisplay", var(--font-sans);
  --px-font-cjk-mono: "OrcaPixelCJKMono", "OrcaPixelUI", var(--font-mono);
  --shadow-card: inset 2px 2px 0 0 var(--px-bevel-hi), 0 3px 0 0 var(--px-drop);
  --shadow-popover: 4px 4px 0 0 var(--px-drop);
  --shadow-mira-offset: 4px 4px 0 0 var(--px-user-drop);
  scrollbar-width: auto;
  scrollbar-color: var(--px-border) var(--surface-subtle);
}}
html.dark[data-style="pixel"] {{
  --bg: #13161c;
  --card: #1b1f28;
  --surface: #232834;
  --surface-subtle: #181c24;
  --code-head: #202530;
  --px-dot: rgba(205, 218, 240, 0.07);
  --px-grid: rgba(205, 218, 240, 0.045);
  --px-border: #4a556a;
  --px-border-strong: #6e7e99;
  --px-border-soft: #2e3545;
  --px-bevel-hi: rgba(255, 255, 255, 0.075);
  --px-bevel-lo: rgba(0, 0, 0, 0.42);
  --px-drop: rgba(4, 6, 10, 0.62);
  --user-bubble-bg: #1a253a;
  --px-user-border: #5585de;
  --px-user-hi: rgba(145, 185, 255, 0.12);
  --px-user-lo: rgba(6, 10, 18, 0.45);
  --px-user-drop: rgba(4, 7, 14, 0.68);
  --px-rail-cell: rgba(205, 218, 240, 0.14);
  --px-led-head: #f07b64;
  --px-strong-fg: #9ec0ff;
  --shadow-card: inset 2px 2px 0 0 var(--px-bevel-hi), 0 3px 0 0 var(--px-drop);
  --shadow-popover: 4px 4px 0 0 var(--px-drop);
  --shadow-mira-offset: 4px 4px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"]::-webkit-scrollbar {{
  width: 14px;
  height: 14px;
}}
html[data-style="pixel"]::-webkit-scrollbar-track {{
  background: var(--surface-subtle);
  border-left: 2px solid var(--px-border-soft);
}}
html[data-style="pixel"]::-webkit-scrollbar-thumb {{
  background: var(--card);
  border: 2px solid var(--px-border);
  box-shadow: inset 2px 2px 0 0 var(--px-bevel-hi), inset -2px -2px 0 0 var(--px-bevel-lo);
}}
html[data-style="pixel"]::-webkit-scrollbar-thumb:hover {{
  background: var(--surface);
  border-color: var(--accent);
}}
html[data-style="pixel"] ::selection {{
  background: var(--accent);
  color: var(--accent-fg);
}}
html[data-style="pixel"] body {{
  background-image:
    linear-gradient(90deg, var(--px-grid) 1px, transparent 1px),
    linear-gradient(var(--px-grid) 1px, transparent 1px),
    conic-gradient(at 2px 2px, transparent 270deg, var(--px-dot) 0);
  background-size: 16px 16px, 16px 16px, 32px 32px;
  cursor: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' shape-rendering='crispEdges'%3E%3Cpath d='M1 1h2v1h1v1h1v1h1v1h1v1h1v1h1v1h1v1h-4v3h-2v-3H3v2H1z' fill='%2316181a'/%3E%3Cpath d='M2 2h1v1h1v1h1v1h1v1h1v1h1v1H6v3H5V9H2z' fill='%23ffffff'/%3E%3C/svg%3E") 1 1, auto;
}}
html[data-style="pixel"] a,
html[data-style="pixel"] button,
html[data-style="pixel"] [role="button"],
html[data-style="pixel"] .img-tile,
html[data-style="pixel"] .inline-img,
html[data-style="pixel"] .minimap-tick,
html[data-style="pixel"] .visual-card,
html[data-style="pixel"] .activity-item summary {{
  cursor: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' shape-rendering='crispEdges'%3E%3Cpath d='M5 1h2v5h5v1h2v5h-1v2H6v-1H4v-2H2V8h3z' fill='%2316181a'/%3E%3Cpath d='M6 2h1v5h5v1h1v4h-1v1H6v-2H4v-2h2z' fill='%23ffffff'/%3E%3C/svg%3E") 5 1, pointer;
}}
html[data-style="pixel"] .ghost-btn,
html[data-style="pixel"] .share-toast,
html[data-style="pixel"] .copy-btn {{
  font-family: var(--px-font-cjk);
  font-synthesis: none;
}}
html[data-style="pixel"] .topbar-doc-title,
html[data-style="pixel"] .minimap-pop-title,
html[data-style="pixel"] .visual-title {{
  font-family: var(--px-font-display);
  font-weight: 400;
  font-synthesis: none;
}}
html[data-style="pixel"] .md-prose h1,
html[data-style="pixel"] .md-prose h2,
html[data-style="pixel"] .md-prose h3,
html[data-style="pixel"] .q-title {{
  font-family: var(--px-font-display);
  font-weight: 400;
  letter-spacing: 0.01em;
  font-synthesis: none;
}}
html[data-style="pixel"] .md-prose h2 {{
  border-bottom: 2px solid var(--px-border-soft);
}}
html[data-style="pixel"] .msg-user-card .md-prose,
html[data-style="pixel"] .msg-user-card .md-prose p,
html[data-style="pixel"] .msg-user-card .md-prose li,
html[data-style="pixel"] .toc-text,
html[data-style="pixel"] .toc-head,
html[data-style="pixel"] .q-badge,
html[data-style="pixel"] .act-tag {{
  font-family: var(--px-font-cjk);
  font-weight: 400;
  font-synthesis: none;
}}
html[data-style="pixel"] .msg-user-card .md-prose strong {{
  font-weight: 400;
  color: var(--px-strong-fg);
  text-shadow: 0.65px 0 0 currentColor;
}}
html[data-style="pixel"] .md-prose ul {{
  list-style: none;
  padding-left: 22px;
}}
html[data-style="pixel"] .md-prose ul > li {{
  position: relative;
}}
html[data-style="pixel"] .md-prose ul > li:not(.task-item)::before {{
  content: "";
  position: absolute;
  left: -15px;
  top: 0.68em;
  width: 5px;
  height: 5px;
  background: var(--accent);
}}
html[data-style="pixel"] .md-prose ul ul > li:not(.task-item)::before {{
  width: 4px;
  height: 4px;
  top: 0.72em;
  background: var(--coral);
}}
html[data-style="pixel"] .md-prose ol > li::marker {{
  font-family: var(--px-font-ui);
  font-size: 0.85em;
  color: var(--accent);
}}
html[data-style="pixel"] .md-prose a {{
  text-decoration: none;
  border-bottom: 2px dotted var(--accent);
  padding: 0 1px;
}}
html[data-style="pixel"] .md-prose a:hover {{
  opacity: 1;
  background: var(--accent-soft);
  border-bottom-style: solid;
}}
html[data-style="pixel"] .md-prose blockquote {{
  padding: 8px 14px;
  border: 2px solid var(--px-border-soft);
  border-left: 4px solid var(--accent);
  background: var(--surface-subtle);
  color: var(--fg);
}}
html[data-style="pixel"] .table-wrap thead th {{
  background-color: var(--surface-subtle);
  background-image: conic-gradient(at 2px 2px, transparent 270deg, var(--px-dot) 0);
  background-size: 6px 6px;
  border-bottom: 2px solid var(--px-border-soft);
}}
html[data-style="pixel"] .table-wrap th,
html[data-style="pixel"] .table-wrap td {{
  border-right: 1px solid var(--px-border-soft);
}}
html[data-style="pixel"] .table-wrap th:last-child,
html[data-style="pixel"] .table-wrap td:last-child {{
  border-right: 0;
}}
html[data-style="pixel"] .doc-meta,
html[data-style="pixel"] .msg-user-time,
html[data-style="pixel"] .msg-asst-meta,
html[data-style="pixel"] .asst-name,
html[data-style="pixel"] .asst-provider,
html[data-style="pixel"] .turn-time,
html[data-style="pixel"] .toc-num,
html[data-style="pixel"] .toc-meta,
html[data-style="pixel"] .minimap-pop-foot,
html[data-style="pixel"] .code-lang,
html[data-style="pixel"] .doc-footer,
html[data-style="pixel"] .lightbox-counter,
html[data-style="pixel"] .act-exit {{
  font-family: var(--px-font-ui);
  font-synthesis: none;
}}
/* Full Chinese + Latin + Monospace pixel typography across prose and code */
html[data-style="pixel"] body,
html[data-style="pixel"] .md-prose,
html[data-style="pixel"] .md-prose p,
html[data-style="pixel"] .md-prose li,
html[data-style="pixel"] .md-prose blockquote,
html[data-style="pixel"] .table-wrap td,
html[data-style="pixel"] .table-wrap th,
html[data-style="pixel"] .toc-excerpt,
html[data-style="pixel"] .minimap-pop-excerpt,
html[data-style="pixel"] .act-summary {{
  font-family: var(--px-font-cjk);
  font-synthesis: none;
}}
html[data-style="pixel"] .md-prose p,
html[data-style="pixel"] .md-prose ul,
html[data-style="pixel"] .md-prose ol,
html[data-style="pixel"] .md-prose blockquote {{
  font-size: 1rem;
  line-height: 1.84;
  letter-spacing: 0.025em;
}}
html[data-style="pixel"] .md-prose strong,
html[data-style="pixel"] .table-wrap th {{
  font-weight: 400;
  color: var(--px-strong-fg);
  text-shadow: 0.65px 0 0 currentColor;
}}
html[data-style="pixel"] .md-prose code,
html[data-style="pixel"] .code-block pre,
html[data-style="pixel"] .code-block pre code,
html[data-style="pixel"] .act-pre {{
  font-family: var(--px-font-cjk-mono);
  font-size: 0.875rem;
  line-height: 1.68;
  font-synthesis: none;
}}
html[data-style="pixel"] .md-prose code {{
  padding: 2px 6px;
}}
html[data-style="pixel"] .table-wrap th {{
  font-size: 0.8125rem;
  line-height: 1.45;
}}
html[data-style="pixel"] .table-wrap td {{
  font-size: 0.875rem;
  line-height: 1.6;
}}
html[data-style="pixel"] .table-wrap th code,
html[data-style="pixel"] .table-wrap td code {{
  font-size: 0.8125rem;
  padding: 1px 5px;
}}
html[data-style="pixel"] .md-prose h1,
html[data-style="pixel"] .md-prose h2,
html[data-style="pixel"] .md-prose h3,
html[data-style="pixel"] .doc-header h1 {{
  font-family: var(--px-font-cjk);
  text-shadow: 0.75px 0 0 currentColor;
}}
html[data-style="pixel"] .brand-wordmark {{
  font-family: var(--px-font-ui);
  font-weight: 400;
  letter-spacing: 0.02em;
  font-synthesis: none;
}}
html[data-style="pixel"] .brand-wrap:hover .brand-logo {{
  transform: translateY(-2px);
}}
html[data-style="pixel"] .topbar[data-scrolled="true"] {{
  background: var(--bg);
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  border-bottom: 2px solid var(--px-border-soft);
}}
html[data-style="pixel"] .read-progress {{
  height: 5px;
  bottom: -2px;
  background-color: var(--bg);
  border-top: 1px solid var(--px-border-soft);
  border-bottom: 1px solid var(--px-border-soft);
  background-image: repeating-linear-gradient(90deg, var(--px-rail-cell) 0 6px, transparent 6px 8px);
  background-position: 0 0;
  background-size: 8px 100%;
  opacity: 0;
  transition: opacity 140ms steps(2);
}}
html[data-style="pixel"] .topbar[data-scrolled="true"] .read-progress {{
  opacity: 1;
}}
html[data-style="pixel"] .read-progress-bar {{
  position: relative;
  height: 100%;
  width: var(--read-px, 0px);
  background-color: transparent;
  background-image: repeating-linear-gradient(90deg, var(--accent) 0 6px, transparent 6px 8px);
  background-position: 0 0;
  background-size: 8px 100%;
  transform: none !important;
  opacity: 1;
  overflow: hidden;
}}
html[data-style="pixel"] .read-progress-bar::after {{
  content: "";
  position: absolute;
  right: 0;
  top: 0;
  width: 6px;
  height: 100%;
  background: var(--px-led-head);
}}
html[data-style="pixel"] .ghost-btn {{
  height: 28px;
  padding: 0 10px;
  margin: 2px;
  border: 0;
  border-radius: 0;
  background: var(--card);
  color: var(--fg);
  box-shadow:
    0 -2px 0 0 var(--px-border),
    0 2px 0 0 var(--px-border),
    -2px 0 0 0 var(--px-border),
    2px 0 0 0 var(--px-border),
    inset 2px 2px 0 0 var(--px-bevel-hi),
    inset -2px -2px 0 0 var(--px-bevel-lo),
    0 4px 0 0 var(--px-drop);
  transition: transform 90ms steps(2), box-shadow 90ms steps(2), background-color 120ms steps(2), color 120ms steps(2);
}}
html[data-style="pixel"] .ghost-btn:hover {{
  background: var(--surface-subtle);
  transform: translateY(-1px);
  box-shadow:
    0 -2px 0 0 var(--px-border-strong),
    0 2px 0 0 var(--px-border-strong),
    -2px 0 0 0 var(--px-border-strong),
    2px 0 0 0 var(--px-border-strong),
    inset 2px 2px 0 0 var(--px-bevel-hi),
    inset -2px -2px 0 0 var(--px-bevel-lo),
    0 5px 0 0 var(--px-drop);
}}
html[data-style="pixel"] .ghost-btn:active,
html[data-style="pixel"] .ghost-btn.is-pressed {{
  transform: translateY(2px);
  box-shadow:
    0 -2px 0 0 var(--px-border-strong),
    0 2px 0 0 var(--px-border-strong),
    -2px 0 0 0 var(--px-border-strong),
    2px 0 0 0 var(--px-border-strong),
    inset 2px 2px 0 0 var(--px-bevel-lo),
    inset -2px -2px 0 0 var(--px-bevel-hi);
}}
html[data-style="pixel"] .icon-btn {{
  width: 28px;
  height: 28px;
  padding: 0;
  justify-content: center;
}}
html[data-style="pixel"] .style-btn {{
  background: var(--card);
  color: var(--fg);
}}
html[data-style="pixel"] .style-btn:hover {{
  transform: none;
}}
html[data-style="pixel"] .st-sq,
html[data-vt-dir="to-pixel"] .st-sq,
html[data-vt-dir="to-mira"] .st-sq {{
  border: 0;
  border-radius: 0;
}}
html[data-vt-dir="to-pixel"] .st-sq,
html[data-vt-dir="to-mira"] .st-sq {{
  transition: none;
}}
html[data-style="pixel"] .st-sq-1,
html[data-vt-dir="to-pixel"] .st-sq-1,
html[data-vt-dir="to-mira"] .st-sq-1 {{ background: #3662d4; }}
html[data-style="pixel"] .st-sq-2,
html[data-vt-dir="to-pixel"] .st-sq-2,
html[data-vt-dir="to-mira"] .st-sq-2 {{ background: #ed7864; }}
html[data-style="pixel"] .st-sq-3,
html[data-vt-dir="to-pixel"] .st-sq-3,
html[data-vt-dir="to-mira"] .st-sq-3 {{ background: #876ce8; }}
html[data-style="pixel"] .st-sq-4,
html[data-vt-dir="to-pixel"] .st-sq-4,
html[data-vt-dir="to-mira"] .st-sq-4 {{ background: #4eb882; }}
html.dark[data-style="pixel"] .st-sq-1,
html.dark[data-vt-dir="to-pixel"] .st-sq-1,
html.dark[data-vt-dir="to-mira"] .st-sq-1 {{ background: #5c8ef2; }}
html.dark[data-style="pixel"] .st-sq-2,
html.dark[data-vt-dir="to-pixel"] .st-sq-2,
html.dark[data-vt-dir="to-mira"] .st-sq-2 {{ background: #f28670; }}
html.dark[data-style="pixel"] .st-sq-3,
html.dark[data-vt-dir="to-pixel"] .st-sq-3,
html.dark[data-vt-dir="to-mira"] .st-sq-3 {{ background: #9d84f5; }}
html.dark[data-style="pixel"] .st-sq-4,
html.dark[data-vt-dir="to-pixel"] .st-sq-4,
html.dark[data-vt-dir="to-mira"] .st-sq-4 {{ background: #56c48e; }}
html[data-style="pixel"] #toc-toggle {{
  width: 68px;
  padding: 0;
  justify-content: center;
}}
@media (max-width: 640px) {{
  html[data-style="pixel"] .brand-wordmark {{
    font-size: 0.8125rem;
    letter-spacing: 0;
  }}
  html[data-style="pixel"] .ghost-btn {{
    padding: 0 8px;
  }}
  html[data-style="pixel"] .ghost-btn.icon-btn {{
    width: 28px;
    height: 28px;
    padding: 0;
    justify-content: center;
  }}
  html[data-style="pixel"] #toc-toggle {{
    width: 68px;
    padding: 0;
  }}
}}
html[data-style="pixel"] .share-btn[data-copied="true"] {{
  background: var(--user-bubble-bg);
  color: var(--accent);
  box-shadow:
    0 -2px 0 0 var(--px-user-border),
    0 2px 0 0 var(--px-user-border),
    -2px 0 0 0 var(--px-user-border),
    2px 0 0 0 var(--px-user-border),
    inset 2px 2px 0 0 var(--px-user-hi),
    inset -2px -2px 0 0 var(--px-user-lo),
    0 4px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .theme-coin-btn {{
  border-radius: 0;
}}
html[data-style="pixel"] .coin-shadow {{
  display: block;
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: -2px;
  height: 2px;
  background: var(--px-drop);
  pointer-events: none;
  transition: transform 120ms steps(2), opacity 120ms steps(2);
}}
html[data-style="pixel"] .theme-coin-btn:hover .coin-shadow {{
  transform: translateY(1px);
  opacity: 0.78;
}}
html[data-style="pixel"] .theme-coin-btn:active .coin-shadow,
html[data-style="pixel"] .theme-coin-btn.is-pressed .coin-shadow {{
  opacity: 0;
}}
html[data-style="pixel"] .theme-coin-btn:active .theme-coin-rotor,
html[data-style="pixel"] .theme-coin-btn.is-pressed .theme-coin-rotor {{
  transform: rotateY(0deg) translateY(1px);
}}
html.dark[data-style="pixel"] .theme-coin-btn:active .theme-coin-rotor,
html.dark[data-style="pixel"] .theme-coin-btn.is-pressed .theme-coin-rotor {{
  transform: rotateY(180deg) translateY(1px);
}}
html[data-style="pixel"] .theme-coin-rotor {{
  border-radius: 0;
  transition: transform 140ms cubic-bezier(0.22, 1, 0.36, 1);
}}
html[data-style="pixel"] .coin-edge {{
  inset: 0;
  border-radius: 0;
  background: linear-gradient(180deg, #c99a3b 0%, #6892e6 100%);
  clip-path: polygon(
    10px 2px, 22px 2px, 26px 6px, 30px 10px,
    30px 22px, 26px 26px, 22px 30px, 10px 30px,
    6px 26px, 2px 22px, 2px 10px, 6px 6px
  );
}}
html[data-style="pixel"] .coin-face {{
  background: transparent;
  border: 0;
  box-shadow: none;
  border-radius: 0;
}}
html[data-style="pixel"] .coin-svg {{
  display: block;
  width: 32px;
  height: 32px;
}}
html[data-style="pixel"] .doc-header {{
  border-bottom: 0;
}}
html[data-style="pixel"] .doc-header::before {{
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  bottom: -1px;
  height: 2px;
  background: repeating-linear-gradient(90deg, var(--px-border-soft) 0 4px, transparent 4px 10px);
}}
html[data-style="pixel"] .doc-header h1 {{
  font-family: var(--px-font-display);
  font-weight: 600;
  letter-spacing: -0.01em;
  line-height: 1.24;
  text-shadow: none;
  animation-timing-function: steps(4);
}}
html[data-style="pixel"] .doc-meta {{
  animation-timing-function: steps(4);
}}
html[data-style="pixel"] .doc-header::after {{
  z-index: 1;
  height: 4px;
  width: 68px;
  bottom: -2px;
  border-radius: 0;
  background: linear-gradient(90deg, var(--accent) 0 20px, transparent 20px 24px, var(--coral) 24px 44px, transparent 44px 48px, var(--violet) 48px 68px);
  animation-timing-function: steps(4);
}}
html[data-style="pixel"] .mira-accent-chip {{
  font-family: var(--px-font-ui);
  font-weight: 400;
  letter-spacing: 0.02em;
  font-synthesis: none;
  border: 0;
  border-radius: 0;
  margin: 2px;
  padding: 2px 9px;
  box-shadow:
    0 -2px 0 0 var(--px-user-border),
    0 2px 0 0 var(--px-user-border),
    -2px 0 0 0 var(--px-user-border),
    2px 0 0 0 var(--px-user-border),
    inset 2px 2px 0 0 rgba(255, 255, 255, 0.22),
    0 2px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .exchange-sep,
html[data-style="pixel"] .md-prose hr {{
  border-top: 0;
  height: 2px;
  background: repeating-linear-gradient(90deg, var(--px-border-soft) 0 4px, transparent 4px 10px);
}}
html[data-style="pixel"] .msg-user-wrap {{
  gap: 8px;
}}
html[data-style="pixel"] .msg-user-card {{
  position: relative;
  border: 0;
  border-radius: 0;
  margin: 2px 2px 4px;
  box-shadow:
    0 -2px 0 0 var(--px-user-border),
    0 2px 0 0 var(--px-user-border),
    -2px 0 0 0 var(--px-user-border),
    2px 0 0 0 var(--px-user-border),
    inset 2px 2px 0 0 var(--px-user-hi),
    inset -2px -2px 0 0 var(--px-user-lo),
    0 4px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .msg-user-wrap.just-jumped .msg-user-card {{
  animation: px-turn-arrive 640ms steps(4);
}}
html[data-style="pixel"] .code-block,
html[data-style="pixel"] .table-wrap,
html[data-style="pixel"] .md-alert,
html[data-style="pixel"] .question-card,
html[data-style="pixel"] .activity-item,
html[data-style="pixel"] .toc-item {{
  border-radius: 0;
  border: 2px solid var(--px-border);
  box-shadow: inset 2px 2px 0 0 var(--px-bevel-hi), 0 3px 0 0 var(--px-drop);
}}
html[data-style="pixel"] .md-alert,
html[data-style="pixel"] .question-card {{
  border-left-width: 4px;
}}
html[data-style="pixel"] .md-alert-note,
html[data-style="pixel"] .question-card {{ border-left-color: var(--accent); }}
html[data-style="pixel"] .md-alert-tip {{ border-left-color: #1f7a53; }}
html[data-style="pixel"] .md-alert-important {{ border-left-color: var(--violet); }}
html[data-style="pixel"] .md-alert-warning {{ border-left-color: #d97706; }}
html[data-style="pixel"] .md-alert-caution {{ border-left-color: var(--coral); }}
html[data-style="pixel"] .code-head {{
  border-bottom: 2px solid var(--px-border-soft);
}}
html[data-style="pixel"] .code-lang {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
}}
html[data-style="pixel"] .code-lang::before {{
  content: "";
  display: inline-block;
  width: 6px;
  height: 6px;
  background: #ec6a52;
  box-shadow: 10px 0 0 #e5a93c, 20px 0 0 #3ca66e;
  margin-right: 22px;
  flex-shrink: 0;
}}
html[data-style="pixel"] .md-prose code {{
  border-radius: 0;
  border: 1px solid var(--px-border-soft);
  box-shadow: inset 0 -1px 0 0 var(--px-bevel-lo);
}}
html[data-style="pixel"] .img-tile,
html[data-style="pixel"] .inline-img,
html[data-style="pixel"] .img-zoom-hint,
html[data-style="pixel"] .copy-btn {{
  border-radius: 0;
}}
html[data-style="pixel"] .img-tile,
html[data-style="pixel"] .inline-img {{
  padding: 3px;
  background: var(--card);
  border: 2px solid var(--px-border);
  box-shadow: inset 2px 2px 0 0 var(--px-bevel-hi), 4px 4px 0 0 var(--px-drop);
}}
html[data-style="pixel"] .img-tile:hover {{
  transform: translate(-1px, -1px);
  border-color: var(--px-border-strong);
  box-shadow: 5px 5px 0 0 var(--px-drop);
}}
html[data-style="pixel"] .msg-user-card .img-tile,
html[data-style="pixel"] .msg-user-card .inline-img {{
  padding: 3px;
  background: var(--card);
  border: 2px solid var(--px-user-border);
  box-shadow: 3px 3px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .msg-user-card .img-tile:hover {{
  transform: translate(-1px, -1px);
  border-color: var(--px-user-border);
  box-shadow: 4px 4px 0 0 var(--px-user-drop);
}}
.px-img-host {{
  position: relative;
  display: block;
  width: fit-content;
  max-width: 100%;
  margin: 12px 0;
}}
.px-img-host .inline-img {{
  margin: 0;
}}
.px-img-canvas {{
  display: none;
  position: absolute;
  inset: 3px;
  width: calc(100% - 6px);
  height: calc(100% - 6px);
  image-rendering: pixelated;
  image-rendering: crisp-edges;
  pointer-events: none;
  z-index: 1;
}}
.img-zoom-hint {{
  z-index: 2;
}}
.px-img-hd-tag {{
  display: none;
  position: absolute;
  left: 8px;
  bottom: 8px;
  z-index: 2;
  padding: 2px 6px;
  font-family: var(--px-font-cjk);
  font-size: 11px;
  line-height: 1.25;
  color: #ffffff;
  background: rgba(20, 24, 32, 0.88);
  border: 1px solid rgba(255, 255, 255, 0.36);
  box-shadow: 2px 2px 0 0 rgba(0, 0, 0, 0.45);
  pointer-events: none;
}}
html[data-style="pixel"] .px-img-canvas {{
  display: block;
}}
html[data-style="pixel"] .px-img-hd-tag {{
  display: inline-flex;
  align-items: center;
}}
html[data-style="pixel"] .visual-card {{
  border-radius: 0;
  border: 2px solid var(--px-user-border);
  box-shadow: 4px 4px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .visual-card:hover {{
  transform: translate(-1px, -1px);
  box-shadow: 5px 5px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .minimap-tick .tick-bar {{
  border-radius: 0;
  width: 8px;
  height: 2px;
  transition: width 140ms steps(3), background-color 140ms steps(2), height 140ms steps(2);
}}
html[data-style="pixel"] .minimap-tick[data-dist="1"] .tick-bar {{
  width: 18px;
}}
html[data-style="pixel"] .minimap-tick[data-dist="2"] .tick-bar {{
  width: 12px;
}}
html[data-style="pixel"] .minimap-tick[data-dist="3"] .tick-bar {{
  width: 8px;
}}
html[data-style="pixel"] .minimap-tick[data-bookmarked="true"] .tick-bar {{
  background: var(--coral);
}}
html[data-style="pixel"] .minimap-tick[data-dist="0"] .tick-bar {{
  width: 26px;
  height: 4px;
  background: var(--accent);
  box-shadow: 0 2px 0 0 var(--px-user-drop);
}}
html[data-style="pixel"] .minimap-popover {{
  border: 0;
  border-radius: 0;
  background: var(--card);
  box-shadow:
    0 -2px 0 0 var(--px-border),
    0 2px 0 0 var(--px-border),
    -2px 0 0 0 var(--px-border),
    2px 0 0 0 var(--px-border),
    inset 2px 2px 0 0 var(--px-bevel-hi),
    inset -2px -2px 0 0 var(--px-bevel-lo),
    4px 4px 0 0 var(--px-drop);
  transition: opacity 150ms steps(3), transform 180ms steps(4);
}}
html[data-style="pixel"] .minimap-pop-bm {{
  border-radius: 0;
}}
html[data-style="pixel"] .minimap-pop-bm[aria-pressed="true"] .bm-px-fill {{
  opacity: 1;
}}
html[data-style="pixel"] .mobile-turn-nav {{
  right: 14px;
  bottom: calc(18px + env(safe-area-inset-bottom, 0px));
  padding: 2px;
  gap: 2px;
  margin: 2px;
  border: 0;
  border-radius: 0;
  background: var(--card);
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  box-shadow:
    0 -2px 0 0 var(--px-border),
    0 2px 0 0 var(--px-border),
    -2px 0 0 0 var(--px-border),
    2px 0 0 0 var(--px-border),
    inset 2px 2px 0 0 var(--px-bevel-hi),
    inset -2px -2px 0 0 var(--px-bevel-lo),
    0 4px 0 0 var(--px-drop);
}}
html[data-style="pixel"] .mobile-turn-btn {{
  width: 36px;
  height: 34px;
  border-radius: 0;
}}
html[data-style="pixel"] .mobile-turn-sep {{
  width: 22px;
  height: 2px;
  background: var(--px-border-soft);
}}
html[data-style="pixel"] .toc-drawer {{
  border-left: 2px solid var(--px-border);
}}
html[data-style="pixel"] .share-toast {{
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 0;
  border-radius: 0;
  box-shadow:
    0 -2px 0 0 var(--px-border-strong),
    0 2px 0 0 var(--px-border-strong),
    -2px 0 0 0 var(--px-border-strong),
    2px 0 0 0 var(--px-border-strong),
    0 4px 0 0 var(--px-drop);
  transform: translate3d(-50%, -6px, 0);
  transition: opacity 120ms steps(2), transform 140ms steps(2);
}}
html[data-style="pixel"] .share-toast.open {{
  transform: translate3d(-50%, 0, 0);
}}
html[data-style="pixel"] .share-toast::before {{
  content: "";
  width: 6px;
  height: 6px;
  background: var(--px-led-head);
  flex-shrink: 0;
}}
html[data-style="pixel"] .lightbox-counter,
html[data-style="pixel"] .lightbox-close,
html[data-style="pixel"] .lightbox-nav {{
  border-radius: 0;
  border: 2px solid rgba(255, 255, 255, 0.28);
  background: rgba(19, 22, 28, 0.88);
  box-shadow: inset 2px 2px 0 0 rgba(255, 255, 255, 0.12), 0 3px 0 0 rgba(0, 0, 0, 0.45);
}}
html[data-style="pixel"] .lightbox img {{
  border-radius: 0;
  border: 2px solid rgba(255, 255, 255, 0.28);
  box-shadow: 0 6px 0 0 rgba(0, 0, 0, 0.55);
}}
html[data-style="pixel"] [data-reveal="done"] {{
  transition: opacity 280ms steps(4), transform 280ms steps(4);
}}
html[data-style="pixel"] .copy-btn[data-copied="true"],
html[data-style="pixel"] .minimap-pop-bm.popping svg,
html[data-style="pixel"] .lightbox.open img {{
  animation-timing-function: steps(4);
}}
@media (prefers-reduced-motion: reduce) {{
  html {{ scroll-behavior: auto; }}
  [data-reveal="pending"] {{
    opacity: 1 !important;
    transform: none !important;
  }}
  .style-px-icon,
  .st-sq,
  .style-btn.is-shrinking .style-px-icon {{
    animation: none !important;
  }}
  .theme-coin-btn:hover .theme-coin-rotor {{ transform: rotateY(0deg); }}
  html.dark .theme-coin-btn:hover .theme-coin-rotor {{ transform: rotateY(180deg); }}
  *, *::before, *::after {{
    transition-duration: 0.01ms !important;
    transition-delay: 0ms !important;
    animation-duration: 0.01ms !important;
    animation-delay: 0ms !important;
  }}
}}
</style>
</head>
<body>
<header class="topbar" id="topbar" data-scrolled="false">
  <div class="topbar-inner">
    <div class="top-left">
      <a class="brand-wrap" href="#top" aria-label="返回顶部">
        <svg class="brand-logo icon-modern" width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
          <circle cx="12" cy="12" r="9.5" stroke="currentColor" stroke-width="1.8"/>
          <path d="M8.5 14.2c1.2 1.8 4.9 1.9 6.8-.3 1.4-1.6 1.2-4.6-.8-6-1.9-1.3-4.9-.8-6.1 1.1-.8 1.3-.7 3.7.1 5.2Z" fill="currentColor" fill-opacity="0.16" stroke="currentColor" stroke-width="1.6"/>
          <circle cx="14.2" cy="10.2" r="1.1" fill="currentColor"/>
        </svg>
        <svg class="brand-logo icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
          <rect x="7" y="1" width="2" height="2"/>
          <rect x="6" y="3" width="2" height="2"/>
          <rect x="4" y="5" width="9" height="2"/>
          <rect x="2" y="7" width="12" height="4"/>
          <rect x="1" y="9" width="2" height="2"/>
          <rect x="1" y="11" width="1" height="2"/>
          <rect x="4" y="11" width="8" height="2"/>
          <rect x="5" y="13" width="3" height="1"/>
          <rect x="10" y="7" width="2" height="1" fill="var(--bg)"/>
          <rect x="6" y="11" width="4" height="1" fill="var(--bg)"/>
        </svg>
        <span class="brand-wordmark">Session Share</span>
      </a>
      <span class="topbar-sep" aria-hidden="true">/</span>
      <span class="topbar-doc-title" title="{title}">{title}</span>
    </div>
    <div class="top-actions">
      <button type="button" class="ghost-btn icon-btn style-btn" id="style-toggle" aria-label="切换为像素风格" aria-pressed="false" title="切换为像素风格">
        <span class="style-px-icon" aria-hidden="true">
          <span class="st-sq st-sq-1"></span>
          <span class="st-sq st-sq-2"></span>
          <span class="st-sq st-sq-3"></span>
          <span class="st-sq st-sq-4"></span>
        </span>
      </button>
      <button type="button" class="ghost-btn icon-btn share-btn" id="share-btn" data-share-title="{title}" aria-label="复制会话标题与链接" title="复制会话标题与链接">
        <svg class="icon-share icon-modern" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"></path>
          <polyline points="16 6 12 2 8 6"></polyline>
          <line x1="12" y1="2" x2="12" y2="15"></line>
        </svg>
        <svg class="icon-share icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
          <rect x="7" y="2" width="2" height="8"/>
          <rect x="5" y="4" width="2" height="2"/>
          <rect x="9" y="4" width="2" height="2"/>
          <rect x="2" y="9" width="2" height="5"/>
          <rect x="12" y="9" width="2" height="5"/>
          <rect x="2" y="12" width="12" height="2"/>
        </svg>
        <svg class="icon-check icon-modern" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="20 6 9 17 4 12"></polyline>
        </svg>
        <svg class="icon-check icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
          <rect x="2" y="8" width="2" height="2"/>
          <rect x="4" y="10" width="2" height="2"/>
          <rect x="6" y="12" width="2" height="2"/>
          <rect x="8" y="10" width="2" height="2"/>
          <rect x="10" y="8" width="2" height="2"/>
          <rect x="12" y="6" width="2" height="2"/>
        </svg>
      </button>
      <button type="button" class="ghost-btn" id="toc-toggle">
        <svg class="icon-modern" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
          <line x1="4" y1="6" x2="20" y2="6"></line>
          <line x1="4" y1="12" x2="14" y2="12"></line>
          <line x1="4" y1="18" x2="18" y2="18"></line>
        </svg>
        <svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
          <rect x="2" y="3" width="12" height="2"/>
          <rect x="2" y="7" width="8" height="2"/>
          <rect x="2" y="11" width="10" height="2"/>
        </svg>
        <span>目录</span>
      </button>
      <button type="button" class="theme-coin-btn" id="theme-toggle" aria-label="切换为深色主题" aria-pressed="false" title="切换为深色主题">
        <span class="coin-shadow" aria-hidden="true"></span>
        <span class="theme-coin-rotor" aria-hidden="true">
          <span class="coin-edge"></span>
          <span class="coin-face coin-front">
            <svg class="icon-modern" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="4"></circle>
              <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"></path>
            </svg>
            <svg class="coin-svg icon-pixel" width="32" height="32" viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
              <g fill="#6e4e18">
                <rect x="5" y="0" width="6" height="1"/><rect x="3" y="1" width="2" height="1"/><rect x="11" y="1" width="2" height="1"/>
                <rect x="2" y="2" width="1" height="1"/><rect x="13" y="2" width="1" height="1"/>
                <rect x="1" y="3" width="1" height="2"/><rect x="14" y="3" width="1" height="2"/>
                <rect x="0" y="5" width="1" height="6"/><rect x="15" y="5" width="1" height="6"/>
                <rect x="1" y="11" width="1" height="2"/><rect x="14" y="11" width="1" height="2"/>
                <rect x="2" y="13" width="1" height="1"/><rect x="13" y="13" width="1" height="1"/>
                <rect x="3" y="14" width="2" height="1"/><rect x="11" y="14" width="2" height="1"/><rect x="5" y="15" width="6" height="1"/>
              </g>
              <g fill="#fbf0cd">
                <rect x="5" y="1" width="6" height="1"/><rect x="3" y="2" width="10" height="1"/>
                <rect x="2" y="3" width="12" height="2"/><rect x="1" y="5" width="14" height="6"/>
                <rect x="2" y="11" width="12" height="2"/><rect x="3" y="13" width="10" height="1"/><rect x="5" y="14" width="6" height="1"/>
              </g>
              <g fill="#fffdf3">
                <rect x="5" y="1" width="6" height="1"/><rect x="3" y="2" width="2" height="1"/>
                <rect x="2" y="3" width="1" height="2"/><rect x="1" y="5" width="1" height="6"/>
              </g>
              <g fill="#e2c374">
                <rect x="5" y="14" width="6" height="1"/><rect x="11" y="13" width="2" height="1"/>
                <rect x="13" y="11" width="1" height="2"/><rect x="14" y="5" width="1" height="6"/>
              </g>
              <g fill="#a1560b">
                <rect x="6" y="6" width="4" height="4"/>
                <rect x="7" y="3" width="2" height="2"/><rect x="7" y="11" width="2" height="2"/>
                <rect x="3" y="7" width="2" height="2"/><rect x="11" y="7" width="2" height="2"/>
                <rect x="4" y="4" width="1" height="1"/><rect x="11" y="4" width="1" height="1"/>
                <rect x="4" y="11" width="1" height="1"/><rect x="11" y="11" width="1" height="1"/>
              </g>
            </svg>
          </span>
          <span class="coin-face coin-back">
            <svg class="icon-modern" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"></path>
            </svg>
            <svg class="coin-svg icon-pixel" width="32" height="32" viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
              <g fill="#6892e6">
                <rect x="5" y="0" width="6" height="1"/><rect x="3" y="1" width="2" height="1"/><rect x="11" y="1" width="2" height="1"/>
                <rect x="2" y="2" width="1" height="1"/><rect x="13" y="2" width="1" height="1"/>
                <rect x="1" y="3" width="1" height="2"/><rect x="14" y="3" width="1" height="2"/>
                <rect x="0" y="5" width="1" height="6"/><rect x="15" y="5" width="1" height="6"/>
                <rect x="1" y="11" width="1" height="2"/><rect x="14" y="11" width="1" height="2"/>
                <rect x="2" y="13" width="1" height="1"/><rect x="13" y="13" width="1" height="1"/>
                <rect x="3" y="14" width="2" height="1"/><rect x="11" y="14" width="2" height="1"/><rect x="5" y="15" width="6" height="1"/>
              </g>
              <g fill="#1a243d">
                <rect x="5" y="1" width="6" height="1"/><rect x="3" y="2" width="10" height="1"/>
                <rect x="2" y="3" width="12" height="2"/><rect x="1" y="5" width="14" height="6"/>
                <rect x="2" y="11" width="12" height="2"/><rect x="3" y="13" width="10" height="1"/><rect x="5" y="14" width="6" height="1"/>
              </g>
              <g fill="#344a7a">
                <rect x="5" y="1" width="6" height="1"/><rect x="3" y="2" width="2" height="1"/>
                <rect x="2" y="3" width="1" height="2"/><rect x="1" y="5" width="1" height="6"/>
              </g>
              <g fill="#0e1424">
                <rect x="5" y="14" width="6" height="1"/><rect x="11" y="13" width="2" height="1"/>
                <rect x="13" y="11" width="1" height="2"/><rect x="14" y="5" width="1" height="6"/>
              </g>
              <g fill="#e2eeff">
                <rect x="6" y="3" width="3" height="1"/><rect x="5" y="4" width="3" height="1"/>
                <rect x="4" y="5" width="3" height="1"/><rect x="4" y="6" width="2" height="3"/>
                <rect x="4" y="9" width="3" height="1"/><rect x="5" y="10" width="3" height="1"/>
                <rect x="10" y="10" width="2" height="1"/><rect x="6" y="11" width="5" height="1"/>
                <rect x="7" y="12" width="3" height="1"/>
              </g>
              <rect x="10" y="5" width="1" height="1" fill="#f7d674"/>
            </svg>
          </span>
        </span>
      </button>
    </div>
  </div>
  <div class="read-progress" aria-hidden="true"><div class="read-progress-bar" id="read-progress-bar"></div></div>
</header>

<nav class="minimap-rail" id="minimap-rail" aria-label="对话目录"{minimap_hidden_attr}>
  <div class="minimap-ticks" id="minimap-ticks">{minimap_ticks}</div>
</nav>
<div class="minimap-popover" id="minimap-popover" data-open="false" role="region" aria-label="轮次预览">
  <div class="minimap-pop-head">
    <div class="minimap-pop-title" id="minimap-pop-title"></div>
    <button type="button" class="minimap-pop-bm" id="minimap-pop-bm" aria-label="标记该轮次" aria-pressed="false">
      <svg class="icon-modern" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"></path>
      </svg>
      <svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
        <rect x="3" y="2" width="10" height="2"/>
        <rect x="3" y="4" width="2" height="10"/>
        <rect x="11" y="4" width="2" height="10"/>
        <rect x="5" y="10" width="2" height="2"/>
        <rect x="9" y="10" width="2" height="2"/>
        <rect x="7" y="8" width="2" height="2"/>
        <rect class="bm-px-fill" x="5" y="4" width="6" height="6" opacity="0"/>
      </svg>
    </button>
  </div>
  <div class="minimap-pop-excerpt" id="minimap-pop-excerpt"></div>
  <div class="minimap-pop-foot">
    <span class="minimap-pop-icon" id="minimap-pop-icon" aria-hidden="true"></span>
    <span id="minimap-pop-meta"></span>
  </div>
</div>

<div class="page-shell" id="top">
  <div class="main-col">
    <header class="doc-header">
      <h1>{title}</h1>
      <div class="doc-meta">
        <span class="mira-accent-chip">{provider}</span>
        <span>{doc_meta_tail}</span>
      </div>
    </header>

    <main class="stream">
{stream_html}
    </main>

    <footer class="doc-footer">
      <span><a class="doc-footer-home" href="/">Session Share</a> · {app_name} · {provider} · {mode_badge}</span>
      <span>{updated_at}</span>
    </footer>
  </div>
</div>

<div class="mobile-turn-nav" id="mobile-turn-nav" role="group" aria-label="快速跳转用户消息"{mobile_nav_hidden_attr}>
  <button type="button" class="mobile-turn-btn" id="mobile-prev-turn" aria-label="上一条用户消息" title="上一条用户消息">
    <svg class="icon-modern" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <polyline points="18 15 12 9 6 15"></polyline>
    </svg>
    <svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
      <rect x="7" y="5" width="2" height="2"/>
      <rect x="5" y="7" width="2" height="2"/>
      <rect x="9" y="7" width="2" height="2"/>
      <rect x="3" y="9" width="2" height="2"/>
      <rect x="11" y="9" width="2" height="2"/>
    </svg>
  </button>
  <span class="mobile-turn-sep" aria-hidden="true"></span>
  <button type="button" class="mobile-turn-btn" id="mobile-next-turn" aria-label="下一条用户消息" title="下一条用户消息">
    <svg class="icon-modern" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <polyline points="6 9 12 15 18 9"></polyline>
    </svg>
    <svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges" aria-hidden="true">
      <rect x="3" y="5" width="2" height="2"/>
      <rect x="11" y="5" width="2" height="2"/>
      <rect x="5" y="7" width="2" height="2"/>
      <rect x="9" y="7" width="2" height="2"/>
      <rect x="7" y="9" width="2" height="2"/>
    </svg>
  </button>
</div>

<div class="toc-backdrop" id="toc-backdrop"></div>
<aside class="toc-drawer" id="toc-drawer" aria-label="对话目录">
  <div class="toc-head"><span>对话目录 ({turn_count})</span><button type="button" class="ghost-btn" id="toc-close">关闭</button></div>
  <div class="toc-list">{toc_items}</div>
</aside>

<div class="lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="图片预览">
  <div class="lightbox-bar">
    <span class="lightbox-counter" id="lightbox-counter">1 / 1</span>
    <button type="button" class="lightbox-close" id="lightbox-close" aria-label="关闭">×</button>
  </div>
  <button type="button" class="lightbox-nav prev" id="lightbox-prev" aria-label="上一张" hidden>‹</button>
  <img id="lightbox-img" src="" alt="" />
  <button type="button" class="lightbox-nav next" id="lightbox-next" aria-label="下一张" hidden>›</button>
</div>

<div class="share-toast" id="share-toast" role="status" aria-live="polite"></div>
<canvas class="vt-wave" id="vt-wave" aria-hidden="true"></canvas>
<label class="haptic-offscreen" id="orca-haptic-label" for="orca-haptic-sw" aria-hidden="true">
  <input type="checkbox" switch id="orca-haptic-sw" tabindex="-1" aria-hidden="true" />
</label>

<script>
(function () {{
  var prefersReduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var isIOS = /iP(hone|ad|od)/.test(navigator.userAgent || '') || (navigator.platform === 'MacIntel' && (navigator.maxTouchPoints || 0) > 1);
  var hapticLabel = document.getElementById('orca-haptic-label');

  function triggerHaptic(ms, sourceBtn) {{
    if (prefersReduced) return;
    try {{
      if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {{
        navigator.vibrate(ms || 10);
        return;
      }}
    }} catch (e) {{}}
    if (isIOS && hapticLabel && !(sourceBtn && sourceBtn._fromIosOverlay)) {{
      try {{ hapticLabel.click(); }} catch (e) {{}}
    }}
  }}

  function attachIosHapticOverlay(btn) {{
    if (!btn || !isIOS || prefersReduced || !btn.parentNode) return;
    if (btn._hapticInput) return;
    var host = document.createElement('span');
    host.className = 'haptic-host';
    btn.parentNode.insertBefore(host, btn);
    host.appendChild(btn);
    var inp = document.createElement('input');
    inp.type = 'checkbox';
    inp.setAttribute('switch', '');
    inp.className = 'ios-haptic-overlay';
    inp.tabIndex = -1;
    inp.setAttribute('aria-hidden', 'true');
    inp.disabled = !!btn.disabled;
    host.appendChild(inp);
    btn._hapticInput = inp;
    inp.addEventListener('touchstart', function () {{
      if (!btn.disabled) btn.classList.add('is-pressed');
    }}, {{ passive: true }});
    inp.addEventListener('touchend', function () {{
      btn.classList.remove('is-pressed');
    }}, {{ passive: true }});
    inp.addEventListener('touchcancel', function () {{
      btn.classList.remove('is-pressed');
    }}, {{ passive: true }});
    inp.addEventListener('change', function () {{
      if (btn.disabled) {{
        inp.disabled = true;
        return;
      }}
      btn._fromIosOverlay = true;
      btn.click();
      btn._fromIosOverlay = false;
    }});
  }}

  function isDark() {{ return document.documentElement.classList.contains('dark'); }}
  function getStyle() {{ return document.documentElement.getAttribute('data-style') === 'pixel' ? 'pixel' : 'mira'; }}

  var pxOffCanvas = null;
  function pixelateTarget(hostEl, imgEl) {{
    if (!hostEl || !imgEl || !imgEl.naturalWidth || !imgEl.naturalHeight) return;
    if (hostEl._pxDoneSrc === imgEl.currentSrc && hostEl.querySelector('.px-img-canvas')) return;
    var nw = imgEl.naturalWidth;
    var nh = imgEl.naturalHeight;
    var targetLong = 96;
    var pw, ph;
    if (nw >= nh) {{
      pw = targetLong;
      ph = Math.max(20, Math.round(targetLong * (nh / nw)));
    }} else {{
      ph = targetLong;
      pw = Math.max(20, Math.round(targetLong * (nw / nh)));
    }}

    var cv = hostEl.querySelector('.px-img-canvas');
    if (!cv) {{
      cv = document.createElement('canvas');
      cv.className = 'px-img-canvas';
      cv.setAttribute('aria-hidden', 'true');
      hostEl.appendChild(cv);
    }}
    if (!hostEl.querySelector('.px-img-hd-tag')) {{
      var tag = document.createElement('span');
      tag.className = 'px-img-hd-tag';
      tag.setAttribute('aria-hidden', 'true');
      tag.textContent = '原图';
      hostEl.appendChild(tag);
    }}
    cv.width = pw;
    cv.height = ph;
    var ctx = cv.getContext('2d');
    if (!ctx) return;
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, pw, ph);
    ctx.drawImage(imgEl, 0, 0, pw, ph);

    try {{
      var imgData = ctx.getImageData(0, 0, pw, ph);
      var d = imgData.data;
      var bayer = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
      var step = 40;
      for (var y = 0; y < ph; y++) {{
        for (var x = 0; x < pw; x++) {{
          var idx = (y * pw + x) * 4;
          if (d[idx + 3] < 10) continue;
          var threshold = (bayer[((y & 3) << 2) | (x & 3)] / 16 - 0.5) * 20;
          d[idx] = Math.max(0, Math.min(255, Math.round((d[idx] + threshold) / step) * step));
          d[idx + 1] = Math.max(0, Math.min(255, Math.round((d[idx + 1] + threshold) / step) * step));
          d[idx + 2] = Math.max(0, Math.min(255, Math.round((d[idx + 2] + threshold) / step) * step));
        }}
      }}
      ctx.putImageData(imgData, 0, 0);
    }} catch (e) {{}}
    hostEl._pxDoneSrc = imgEl.currentSrc || imgEl.getAttribute('src') || '1';
  }}

  function syncPixelImages() {{
    if (getStyle() !== 'pixel') return;
    var tiles = document.querySelectorAll('.img-tile');
    for (var i = 0; i < tiles.length; i++) {{
      (function (tile) {{
        var img = tile.querySelector('img.chat-img');
        if (!img) return;
        if (img.complete && img.naturalWidth > 0) {{
          pixelateTarget(tile, img);
        }} else if (!img._pxHooked) {{
          img._pxHooked = true;
          img.addEventListener('load', function () {{
            if (getStyle() === 'pixel') pixelateTarget(tile, img);
          }});
        }}
      }})(tiles[i]);
    }}
    var inlines = document.querySelectorAll('img.inline-img');
    for (var j = 0; j < inlines.length; j++) {{
      (function (img) {{
        var host = img.parentElement && img.parentElement.classList.contains('px-img-host')
          ? img.parentElement : null;
        if (!host && img.parentNode) {{
          host = document.createElement('span');
          host.className = 'px-img-host';
          img.parentNode.insertBefore(host, img);
          host.appendChild(img);
        }}
        if (!host) return;
        if (img.complete && img.naturalWidth > 0) {{
          pixelateTarget(host, img);
        }} else if (!img._pxHooked) {{
          img._pxHooked = true;
          img.addEventListener('load', function () {{
            if (getStyle() === 'pixel') pixelateTarget(host, img);
          }});
        }}
      }})(inlines[j]);
    }}
  }}
  function syncVisualThemes() {{
    var scheme = isDark() ? 'dark' : 'light';
    var style = getStyle();
    var frames = document.querySelectorAll('iframe.visual-frame');
    for (var i = 0; i < frames.length; i++) {{
      try {{
        frames[i].contentWindow.postMessage({{ type: 'orca-visual-theme', colorScheme: scheme, style: style }}, '*');
      }} catch (e) {{}}
    }}
  }}

  var styleToggleBtn = document.getElementById('style-toggle');
  var defStyle = document.documentElement.getAttribute('data-default-style') || 'mira';
  var styleKey = 'orca-share-style:' + defStyle + ':' + (location.pathname || '/');
  function updateStyleControl() {{
    if (!styleToggleBtn) return;
    var isPx = getStyle() === 'pixel';
    var nextLabel = isPx ? '切换为现代 Mira 风格' : '切换为像素风格';
    styleToggleBtn.setAttribute('aria-pressed', isPx ? 'true' : 'false');
    styleToggleBtn.setAttribute('title', nextLabel);
    styleToggleBtn.setAttribute('aria-label', nextLabel);
  }}
  var themeSwitchTimer = null;
  function flashThemeTransition() {{
    document.documentElement.classList.add('theme-switching');
    if (themeSwitchTimer) clearTimeout(themeSwitchTimer);
    themeSwitchTimer = setTimeout(function () {{
      document.documentElement.classList.remove('theme-switching');
    }}, 260);
  }}
  var vtCanvas = document.getElementById('vt-wave');
  var activeVt = null;
  var activeRootAnim = null;
  var activeIconAnim = null;
  var fallbackRaf = null;
  var reactorRaf = null;
  var deferredVtRaf = null;
  var deferredVtTimer = null;
  var vtWatchdog = null;
  var transitionSeq = 0;
  var logicalStyle = getStyle();
  var logicalDark = isDark();
  var cachedGridKey = '';
  var cachedGrid = null;
  var offWaveCanvas = null;
  var trailCanvas = null;
  var prewarmScheduled = false;
  var prewarmDone = false;
  var iconShrinkTimer = null;
  var lastReadPct = 0;
  var lastTrackW = 0;
  var POLY_N = 40;
  var POLY_PHI = [];
  var POLY_COS = [];
  var POLY_SIN = [];
  for (var pk = 0; pk < POLY_N; pk++) {{
    var pAng = (pk / POLY_N) * Math.PI * 2 - Math.PI;
    POLY_PHI.push(pAng);
    POLY_COS.push(Math.cos(pAng));
    POLY_SIN.push(Math.sin(pAng));
  }}

  function triggerIconShrink() {{
    if (!styleToggleBtn || prefersReduced) return;
    styleToggleBtn.classList.remove('is-shrinking');
    void styleToggleBtn.offsetWidth;
    styleToggleBtn.classList.add('is-shrinking');
    if (iconShrinkTimer) window.clearTimeout(iconShrinkTimer);
    iconShrinkTimer = window.setTimeout(function () {{
      iconShrinkTimer = null;
      if (styleToggleBtn) styleToggleBtn.classList.remove('is-shrinking');
    }}, 360);
  }}

  function syncStyleIconSpin(s, isRetract) {{
    var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
    if (!iconEl) return;
    var clS = Math.max(0, Math.min(1, s));
    var rotSign = isRetract ? -1 : 1;
    var deg = rotSign * 720 * clS;
    var vwNow = document.documentElement.clientWidth || window.innerWidth || 1280;
    var spinDip = vwNow >= 1600 ? 0.16 : 0.09;
    var sc = 1 - spinDip * Math.sin(Math.PI * clS);
    iconEl.style.transform = 'rotate(' + deg.toFixed(2) + 'deg) scale(' + sc.toFixed(4) + ')';
  }}

  function clearStyleIconSpin() {{
    var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
    if (iconEl) iconEl.style.transform = '';
  }}

  function applyStyleDomSync(styleVal, inVt) {{
    var normalized = styleVal === 'pixel' ? 'pixel' : 'mira';
    if (getStyle() !== normalized) {{
      document.documentElement.setAttribute('data-style', normalized);
    }}
    try {{ localStorage.setItem(styleKey, normalized); }} catch (e) {{}}
    updateStyleControl();
    syncPixelImages();
    syncVisualThemes();
    if (inVt) {{
      if (typeof progressBar !== 'undefined' && progressBar && lastTrackW > 0) {{
        var totalCells = Math.max(1, Math.ceil(lastTrackW / 8));
        var litCells = lastReadPct <= 0.001 ? 0 : (lastReadPct >= 0.995 ? totalCells : Math.max(1, Math.round(lastReadPct * totalCells)));
        var pxWidth = litCells > 0 ? Math.min(lastTrackW, litCells * 8 - 2) : 0;
        progressBar.style.setProperty('--read-px', pxWidth + 'px');
      }}
    }} else if (typeof updateScrollState === 'function' && topbar && progressBar) {{
      updateScrollState();
    }}
  }}

  function applyThemeDomSync(darkVal, triggerCoin) {{
    var nextDark = !!darkVal;
    if (isDark() !== nextDark) {{
      document.documentElement.classList.toggle('dark', nextDark);
    }}
    document.documentElement.style.colorScheme = nextDark ? 'dark' : 'light';
    try {{ localStorage.setItem('orca-share-theme', nextDark ? 'dark' : 'light'); }} catch (e) {{}}
    updateThemeControl();
    if (triggerCoin) triggerCoinFlip(nextDark);
    syncVisualThemes();
  }}

  function reconcileLogicalDom() {{
    if (getStyle() !== logicalStyle) applyStyleDomSync(logicalStyle);
    if (isDark() !== logicalDark) applyThemeDomSync(logicalDark, false);
  }}

  function clearWaveCanvas() {{
    if (!vtCanvas) return;
    var ctx = vtCanvas.getContext('2d');
    if (ctx) {{
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, vtCanvas.width, vtCanvas.height);
    }}
  }}

  function cancelActiveWave() {{
    var wasActive = !!(deferredVtTimer || deferredVtRaf || vtWatchdog || fallbackRaf || reactorRaf || activeRootAnim || activeVt || document.documentElement.hasAttribute('data-vt-wave') || document.documentElement.hasAttribute('data-vt-dir'));
    transitionSeq += 1;
    if (iconShrinkTimer) {{
      window.clearTimeout(iconShrinkTimer);
      iconShrinkTimer = null;
    }}
    if (styleToggleBtn) styleToggleBtn.classList.remove('is-shrinking');
    if (deferredVtTimer) {{
      window.clearTimeout(deferredVtTimer);
      deferredVtTimer = null;
    }}
    if (deferredVtRaf) {{
      window.cancelAnimationFrame(deferredVtRaf);
      deferredVtRaf = null;
    }}
    if (vtWatchdog) {{
      window.clearTimeout(vtWatchdog);
      vtWatchdog = null;
    }}
    if (fallbackRaf) {{
      window.cancelAnimationFrame(fallbackRaf);
      fallbackRaf = null;
    }}
    if (reactorRaf) {{
      window.cancelAnimationFrame(reactorRaf);
      reactorRaf = null;
    }}
    if (activeRootAnim) {{
      try {{ activeRootAnim.cancel(); }} catch (e) {{}}
      activeRootAnim = null;
    }}
    if (activeIconAnim) {{
      try {{ activeIconAnim.cancel(); }} catch (e) {{}}
      activeIconAnim = null;
    }}
    if (activeVt) {{
      var oldVt = activeVt;
      activeVt = null;
      try {{ oldVt.skipTransition(); }} catch (e) {{}}
    }}
    document.documentElement.removeAttribute('data-vt-wave');
    document.documentElement.removeAttribute('data-vt-dir');
    clearStyleIconSpin();
    clearWaveCanvas();
    return wasActive;
  }}

  function armVtWatchdog(seq, ms) {{
    if (vtWatchdog) {{
      window.clearTimeout(vtWatchdog);
      vtWatchdog = null;
    }}
    vtWatchdog = window.setTimeout(function () {{
      vtWatchdog = null;
      if (seq !== transitionSeq) return;
      if (activeRootAnim && activeRootAnim.playState === 'paused') return;
      cancelActiveWave();
      reconcileLogicalDom();
    }}, ms);
  }}

  function cleanupCompletedVt(seq, vt) {{
    if (seq !== transitionSeq || (vt && activeVt && activeVt !== vt)) return;
    var finishedDir = document.documentElement.getAttribute('data-vt-dir');
    var wasStyleDir = finishedDir === 'to-pixel' || finishedDir === 'to-mira';
    if (vtWatchdog) {{
      window.clearTimeout(vtWatchdog);
      vtWatchdog = null;
    }}
    if (reactorRaf) {{
      window.cancelAnimationFrame(reactorRaf);
      reactorRaf = null;
    }}
    if (activeRootAnim) {{
      try {{ activeRootAnim.cancel(); }} catch (e) {{}}
      activeRootAnim = null;
    }}
    if (activeIconAnim) {{
      try {{ activeIconAnim.cancel(); }} catch (e) {{}}
      activeIconAnim = null;
    }}
    activeVt = null;
    document.documentElement.removeAttribute('data-vt-wave');
    document.documentElement.removeAttribute('data-vt-dir');
    clearStyleIconSpin();
    clearWaveCanvas();
    reconcileLogicalDom();
    if (wasStyleDir) triggerIconShrink();
    if (wasStyleDir && typeof updateScrollState === 'function' && !prefersReduced) {{
      window.requestAnimationFrame(updateScrollState);
    }}
  }}

  function buildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride) {{
    var tile = (typeof tileOverride === 'number' && tileOverride >= 7)
      ? tileOverride
      : (vw <= 640 ? 8 : (vw < 900 ? 9 : (vw >= 1600 ? 12 : 10)));
    var ox, oy;
    var iconCol = -9999;
    var iconRow = -9999;
    if (typeof anchorX === 'number' && typeof anchorY === 'number') {{
      var ax = Math.round(anchorX);
      var ay = Math.round(anchorY);
      ox = ax - Math.ceil(ax / tile) * tile;
      oy = ay - Math.ceil(ay / tile) * tile;
      iconCol = Math.round((ax - ox) / tile);
      iconRow = Math.round((ay - oy) / tile);
    }} else {{
      ox = Math.round(((cx - tile * 0.5) % tile + tile) % tile - tile);
      oy = Math.round(((cy - tile * 0.5) % tile + tile) % tile - tile);
    }}
    var tiles = [];
    for (var y = oy, row = 0; y < vh + tile; y += tile, row++) {{
      for (var x = ox, col = 0; x < vw + tile; x += tile, col++) {{
        var tx = x + tile * 0.5;
        var ty = y + tile * 0.5;
        var dist = Math.hypot(tx - cx, ty - cy);
        var h = ((col * 73856093) ^ (row * 19349663)) >>> 0;
        var hm = (((col >> 2) * 19349663) ^ ((row >> 2) * 83492791)) >>> 0;
        var hc = (((col >> 1) * 83492791) ^ ((row >> 1) * 2971215073)) >>> 0;
        var jitter = (((h % 1000) / 1000) - 0.5) * 0.10;
        var bucket = (h >>> 10) % 100;
        var cMix = (h >>> 6) % 100;
        var palIdx = 0;
        var iconSlot = -1;
        if (col === iconCol && row === iconRow) {{
          iconSlot = 0;
          palIdx = 2;
          jitter = 0;
        }} else if (col === iconCol + 1 && row === iconRow) {{
          iconSlot = 1;
          palIdx = 3;
          jitter = 0;
        }} else if (col === iconCol && row === iconRow + 1) {{
          iconSlot = 2;
          palIdx = 5;
          jitter = 0;
        }} else if (col === iconCol + 1 && row === iconRow + 1) {{
          iconSlot = 3;
          palIdx = 4;
          jitter = 0;
        }} else if (bucket < 26) {{
          palIdx = 0;
        }} else if (bucket < 42) {{
          palIdx = 1;
        }} else if (cMix < 35) {{
          palIdx = 2 + ((hm >>> 8) & 7);
        }} else if (cMix < 70) {{
          palIdx = 2 + ((hc >>> 8) & 7);
        }} else {{
          palIdx = 2 + ((h >>> 18) & 7);
        }}
        var trailWeight = palIdx < 2
          ? (0.42 + (((h >>> 2) % 22) / 100))
          : (0.76 + (((h >>> 2) % 24) / 100));
        var ang = Math.atan2(ty - cy, tx - cx);
        tiles.push({{
          x: x,
          y: y,
          col: col,
          row: row,
          iconSlot: iconSlot,
          dist: dist,
          angle: ang,
          cos4A: Math.cos(4 * ang),
          sin4A: Math.sin(4 * ang),
          jitter: jitter,
          basePalIdx: palIdx,
          palIdx: palIdx,
          colorRoll: ((h >>> 11) % 1000) / 1000,
          axis: (col + row + (h & 1)) & 1,
          trailWeight: trailWeight
        }});
      }}
    }}
    tiles.sort(function (a, b) {{ return a.dist - b.dist; }});
    var flipHalf = tile * 8.5;
    var negOffset = flipHalf * 1.5;
    var maxR = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + tile;
    var endR = maxR + 1.4 * flipHalf;
    var totalSpan = negOffset + endR;
    return {{
      tile: tile,
      vw: vw,
      vh: vh,
      cx: cx,
      cy: cy,
      tiles: tiles,
      flipHalf: flipHalf,
      negOffset: negOffset,
      maxR: maxR,
      endR: endR,
      totalSpan: totalSpan,
      s0: negOffset / totalSpan
    }};
  }}

  function randomizeReactorGrid(grid) {{
    if (!grid || !grid.tiles) return;
    var nowMix = (Date.now() & 0xffff) >>> 0;
    var seedA = (((Math.random() * 0x7fffffff) | 0) ^ nowMix ^ 0x9e3779b9) >>> 0;
    var seedB = (((Math.random() * 0x7fffffff) | 0) ^ (seedA << 5) ^ 0x85ebca6b) >>> 0;
    var shiftX = (seedA >>> 3) & 1023;
    var shiftY = (seedB >>> 7) & 1023;
    var palShift = (seedA >>> 13) % 8;
    var tiles = grid.tiles;
    for (var i = 0; i < tiles.length; i++) {{
      var t = tiles[i];
      if (t.iconSlot >= 0) {{
        var iconPal = t.iconSlot === 0 ? 2 : (t.iconSlot === 1 ? 3 : (t.iconSlot === 2 ? 5 : 4));
        t.basePalIdx = iconPal;
        t.palIdx = iconPal;
        t.jitter = 0;
        continue;
      }}
      var rc = (t.col + shiftX) | 0;
      var rr = (t.row + shiftY) | 0;
      var h = (Math.imul(rc, 73856093) ^ Math.imul(rr, 19349663) ^ seedA) >>> 0;
      var hm = (Math.imul(rc >> 2, 19349663) ^ Math.imul(rr >> 2, 83492791) ^ seedB) >>> 0;
      var hc = (Math.imul(rc >> 1, 83492791) ^ Math.imul(rr >> 1, 2971215073) ^ seedA) >>> 0;
      var bucket = (h >>> 10) % 100;
      var cMix = (h >>> 6) % 100;
      var palIdx;
      if (bucket < 26) {{
        palIdx = 0;
      }} else if (bucket < 42) {{
        palIdx = 1;
      }} else if (cMix < 35) {{
        palIdx = 2 + ((((hm >>> 8) & 7) + palShift) & 7);
      }} else if (cMix < 70) {{
        palIdx = 2 + ((((hc >>> 8) & 7) + palShift) & 7);
      }} else {{
        palIdx = 2 + ((((h >>> 18) & 7) + palShift) & 7);
      }}
      t.basePalIdx = palIdx;
      t.palIdx = palIdx;
      t.jitter = (((h % 1000) / 1000) - 0.5) * 0.10;
      t.colorRoll = ((((h >>> 11) ^ (seedB & 1023)) >>> 0) % 1000) / 1000;
      t.axis = (t.col + t.row + (h & 1)) & 1;
      t.trailWeight = palIdx < 2
        ? (0.42 + (((h >>> 2) % 22) / 100))
        : (0.76 + (((h >>> 2) % 24) / 100));
    }}
  }}

  function applyCouplingPalette(grid, isRetract) {{
    if (!grid || !grid.tiles) return;
    var tiles = grid.tiles;
    var TWO_PI = Math.PI * 2;
    var colorReach = grid.maxR * 0.80;
    var rotSign = isRetract ? -1 : 1;
    for (var i = 0; i < tiles.length; i++) {{
      var t = tiles[i];
      if (t.iconSlot >= 0) {{
        t.palIdx = t.iconSlot === 0 ? 2 : (t.iconSlot === 1 ? 3 : (t.iconSlot === 2 ? 5 : 4));
        continue;
      }}
      t.palIdx = t.basePalIdx;
      if (t.dist < colorReach) {{
        var sPassRaw = (t.dist + grid.negOffset) / grid.totalSpan;
        var sPass = isRetract ? (1 - sPassRaw) : sPassRaw;
        var waveThetaPass = rotSign * TWO_PI * sPass;
        var rel = t.angle - waveThetaPass;
        var normA = ((rel + Math.PI) % TWO_PI + TWO_PI) % TWO_PI;
        var quadPalIdx = 2 + (Math.floor(normA / (Math.PI * 0.5)) & 3);
        var dn = t.dist / colorReach;
        var streamProb = Math.pow(Math.max(0, 1 - dn), 0.62);
        if (t.basePalIdx >= 2) {{
          if (t.colorRoll < streamProb * 0.96) t.palIdx = quadPalIdx;
        }} else if (dn < 0.65) {{
          if (t.colorRoll < streamProb * 0.72) t.palIdx = quadPalIdx;
        }}
      }}
    }}
  }}

  function getReactorPalettes(targetDark) {{
    return targetDark
      ? [
          {{ top: '#28303e', back: '#232a36' }},
          {{ top: '#202632', back: '#1c222d' }},
          {{ top: '#5c8ef2', back: '#4e7de0' }},
          {{ top: '#f28670', back: '#e0725c' }},
          {{ top: '#56c48e', back: '#48b07d' }},
          {{ top: '#9d84f5', back: '#8a70e3' }},
          {{ top: '#f2b254', back: '#e09e3e' }},
          {{ top: '#6bb8ff', back: '#57a4eb' }},
          {{ top: '#eb8bb4', back: '#d9759f' }},
          {{ top: '#e6e2d8', back: '#d4cfc3' }}
        ]
      : [
          {{ top: '#f3efe6', back: '#ebe6dc' }},
          {{ top: '#e5e0d4', back: '#dcd6c8' }},
          {{ top: '#3662d4', back: '#2d55bd' }},
          {{ top: '#ed7864', back: '#dc6551' }},
          {{ top: '#4eb882', back: '#40a672' }},
          {{ top: '#876ce8', back: '#765ad6' }},
          {{ top: '#f0a442', back: '#de9231' }},
          {{ top: '#5ba8f5', back: '#4896e3' }},
          {{ top: '#e87aa8', back: '#d66795' }},
          {{ top: '#22262e', back: '#1b1e26' }}
        ];
  }}

  function prepareTrailCanvas(grid, targetDark, dpr) {{
    if (!grid || !grid.tiles) return null;
    if (!trailCanvas) trailCanvas = document.createElement('canvas');
    var cw = Math.max(1, Math.round(grid.vw * dpr));
    var ch = Math.max(1, Math.round(grid.vh * dpr));
    if (trailCanvas.width !== cw) trailCanvas.width = cw;
    if (trailCanvas.height !== ch) trailCanvas.height = ch;
    var tCtx = trailCanvas.getContext('2d');
    if (!tCtx) return null;
    tCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    tCtx.clearRect(0, 0, grid.vw, grid.vh);
    var pals = getReactorPalettes(targetDark);
    var tile = grid.tile;
    var inner = tile - 2;
    var tiles = grid.tiles;
    var lastStyle = '';
    for (var i = 0; i < tiles.length; i++) {{
      var t = tiles[i];
      var fill = pals[t.palIdx].back;
      if (fill !== lastStyle) {{
        tCtx.fillStyle = fill;
        lastStyle = fill;
      }}
      tCtx.globalAlpha = 0.78 * t.trailWeight;
      tCtx.fillRect(t.x + 1, t.y + 1, inner, inner);
    }}
    tCtx.globalAlpha = 1;
    return trailCanvas;
  }}

  function getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride) {{
    var key = Math.round(cx) + ':' + Math.round(cy) + ':' + vw + ':' + vh + ':' +
      (typeof anchorX === 'number' ? Math.round(anchorX) : 'n') + ':' +
      (typeof anchorY === 'number' ? Math.round(anchorY) : 'n') + ':' + (tileOverride || 0);
    if (cachedGrid && cachedGridKey === key) return cachedGrid;
    cachedGridKey = key;
    cachedGrid = buildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
    return cachedGrid;
  }}

  function prewarmStyleTransition() {{
    if (prewarmDone || prefersReduced || !vtCanvas) return;
    prewarmDone = true;
    try {{
      var rootEl = document.documentElement;
      var vw = rootEl.clientWidth || window.innerWidth || 1280;
      var vh = rootEl.clientHeight || window.innerHeight || 800;
      var expandSq = vw <= 640 ? 6 : (vw < 900 ? 7 : (vw >= 1600 ? 10 : 8));
      var tile = expandSq + 2;
      var cx = Number((vw / 2).toFixed(1));
      var cy = Number((vh / 2).toFixed(1));
      var anchorX = null;
      var anchorY = null;
      var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
      if (iconEl && iconEl.getBoundingClientRect) {{
        var ir = iconEl.getBoundingClientRect();
        if (ir.width > 0 && ir.height > 0) {{
          cx = Number((ir.left + ir.width / 2).toFixed(1));
          cy = Number((ir.top + ir.height / 2).toFixed(1));
          var halfExp = expandSq + 1;
          anchorX = cx - halfExp - 1;
          anchorY = cy - halfExp - 1;
        }}
      }}
      getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tile);
      if (vtCanvas.width !== vw) vtCanvas.width = vw;
      if (vtCanvas.height !== vh) vtCanvas.height = vh;
    }} catch (e) {{}}
    try {{
      if (document.fonts && typeof document.fonts.forEach === 'function') {{
        document.fonts.forEach(function (f) {{
          if (f && f.family && f.family.indexOf('OrcaPixelCJK') !== -1 && f.status === 'unloaded' && typeof f.load === 'function') {{
            f.load().catch(function () {{}});
          }}
        }});
      }}
    }} catch (e) {{}}
  }}

  function findFirstTileAtLeast(tiles, targetDist) {{
    var lo = 0;
    var hi = tiles.length;
    while (lo < hi) {{
      var mid = (lo + hi) >> 1;
      if (tiles[mid].dist < targetDist) lo = mid + 1;
      else hi = mid;
    }}
    return lo;
  }}

  function computeWavefrontMetrics(grid, s, isRetract) {{
    var waveS = isRetract ? (1 - s) : s;
    var Rwave = -grid.negOffset + waveS * grid.totalSpan;
    var rotSign = isRetract ? -1 : 1;
    var waveTheta = rotSign * 2 * Math.PI * s;
    var baseAmp = Math.min(grid.tile * 5.6, grid.totalSpan / 33);
    var openEnv = Math.min(1, Math.max(0, Rwave / (grid.tile * 16)));
    var closeEnv = Math.min(1, Math.max(0, (grid.endR - Rwave) / (grid.tile * 14)));
    var ampPx = baseAmp * openEnv * closeEnv;
    var armGlow = 0.14;
    return {{
      waveS: waveS,
      Rwave: Rwave,
      waveTheta: waveTheta,
      ampPx: ampPx,
      armGlow: armGlow
    }};
  }}

  function buildRootClipKeyframes(grid, isRetract) {{
    var K = 36;
    var kfs = new Array(K + 1);
    var zeroPt = grid.cx.toFixed(1) + 'px ' + grid.cy.toFixed(1) + 'px';
    for (var j = 0; j <= K; j++) {{
      var s = j / K;
      var wf = computeWavefrontMetrics(grid, s, isRetract);
      var clipStr;
      if (wf.Rwave <= 0) {{
        var zpts = new Array(POLY_N);
        for (var zk = 0; zk < POLY_N; zk++) zpts[zk] = zeroPt;
        clipStr = 'polygon(' + zpts.join(',') + ')';
      }} else {{
        var pts = new Array(POLY_N);
        var amp = wf.ampPx >= 0.5 ? wf.ampPx : 0;
        for (var k = 0; k < POLY_N; k++) {{
          var rk = amp > 0
            ? Math.max(0, wf.Rwave + amp * (-Math.cos(4 * (POLY_PHI[k] - wf.waveTheta))))
            : wf.Rwave;
          pts[k] = (grid.cx + rk * POLY_COS[k]).toFixed(1) + 'px ' + (grid.cy + rk * POLY_SIN[k]).toFixed(1) + 'px';
        }}
        clipStr = 'polygon(' + pts.join(',') + ')';
      }}
      kfs[j] = {{ clipPath: clipStr, offset: s }};
    }}
    return kfs;
  }}

  function drawReactorFrame(ctx, grid, s, targetDark, isRetract) {{
    var vw = grid.vw;
    var vh = grid.vh;
    var tile = grid.tile;
    var tiles = grid.tiles;
    var flipHalf = grid.flipHalf;
    var twoBand = 2 * flipHalf;
    var wf = computeWavefrontMetrics(grid, s, isRetract);
    var Rwave = wf.Rwave;
    var waveTheta = wf.waveTheta;
    var ampPx = wf.ampPx;
    var armGlow = wf.armGlow;
    var maxShiftDist = ampPx + 0.06 * twoBand;
    var innerCut = Rwave - flipHalf - maxShiftDist - tile;
    var maxDist = Rwave + flipHalf + maxShiftDist + tile;

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.clearRect(0, 0, vw, vh);
    if (s >= 1) return;

    var envFade = isRetract
      ? (s >= 0.14 ? 1 : Math.max(0, s / 0.14))
      : (s <= 0.72 ? 1 : Math.max(0, 1 - (s - 0.72) / 0.26));
    if (envFade <= 0 && Rwave <= -flipHalf) return;

    var flatBg = targetDark ? '#12151a' : '#f7f5ef';
    var pals = getReactorPalettes(targetDark);
    var gap = 1;
    var inner = tile - gap * 2;
    var safeR = Math.max(1, Rwave);

    var startIdx = 0;
    if (trailCanvas && envFade > 0.01 && innerCut > tile * 2) {{
      ctx.globalCompositeOperation = 'source-over';
      ctx.globalAlpha = envFade;
      ctx.drawImage(trailCanvas, 0, 0, vw, vh);
      ctx.globalCompositeOperation = 'destination-in';
      ctx.globalAlpha = 1;
      var g = ctx.createRadialGradient(grid.cx, grid.cy, 0, grid.cx, grid.cy, innerCut);
      var stops = [0, 0.18, 0.36, 0.54, 0.72, 0.92, 0.995];
      for (var si = 0; si < stops.length; si++) {{
        var fr = stops[si];
        var rn = Math.min(1, (fr * innerCut) / safeR);
        g.addColorStop(fr, 'rgba(0,0,0,' + (rn * (0.72 + 0.28 * rn)).toFixed(4) + ')');
      }}
      g.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, vw, vh);
      ctx.globalCompositeOperation = 'source-over';
      startIdx = findFirstTileAtLeast(tiles, innerCut - tile * 0.78);
    }}

    var clearEdge = innerCut + tile * 0.78;
    var c4w = ampPx > 0 ? Math.cos(4 * waveTheta) : 1;
    var s4w = ampPx > 0 ? Math.sin(4 * waveTheta) : 0;
    var lastFill = '';
    var lastAlpha = -1;

    for (var i = startIdx; i < tiles.length; i++) {{
      var t = tiles[i];
      if (t.dist > maxDist) break;
      var tx = t.x;
      var ty = t.y;
      if (startIdx > 0 && t.dist < clearEdge) {{
        ctx.clearRect(tx, ty, tile, tile);
      }}

      var spiralVal = ampPx > 0 ? -(t.cos4A * c4w + t.sin4A * s4w) : 0;
      var rFront = ampPx > 0 ? (Rwave + ampPx * spiralVal) : Rwave;
      var u = (rFront - t.dist) / twoBand + 0.5 + t.jitter;
      if (u <= 0) continue;

      var pal = pals[t.palIdx];
      var fill, qAlpha;

      if (u >= 1.0) {{
        var norm = t.dist / safeR;
        if (norm > 1) norm = 1;
        var armDecay = u < 1.15 ? Math.max(0, 1 - (u - 0.95) / 0.20) : 0;
        var armBoost = armGlow > 0 && armDecay > 0 ? Math.max(0.75, 1 + armGlow * spiralVal * armDecay) : 1;
        var radAlpha = Math.min(0.92, (norm * (0.72 + 0.28 * norm)) * 0.78 * t.trailWeight * armBoost * envFade);
        if (radAlpha < 0.03) continue;
        qAlpha = ((radAlpha * 50 + 0.5) | 0) * 0.02;
        if (qAlpha !== lastAlpha) {{ ctx.globalAlpha = qAlpha; lastAlpha = qAlpha; }}
        fill = pal.back;
        if (fill !== lastFill) {{ ctx.fillStyle = fill; lastFill = fill; }}
        ctx.fillRect(tx + gap, ty + gap, inner, inner);
        continue;
      }}

      if (u < 0.28) {{
        var p = u / 0.28;
        var easeOut = 1 - Math.pow(1 - p, 2.2);
        var sz = Math.max(2, Math.round(inner * (0.45 + 0.55 * easeOut)));
        var off = Math.floor((tile - sz) * 0.5);
        var capAlpha = Math.min(1, p * 1.15) * envFade;
        if (capAlpha < 0.03) continue;
        qAlpha = ((capAlpha * 50 + 0.5) | 0) * 0.02;
        if (qAlpha !== lastAlpha) {{ ctx.globalAlpha = qAlpha; lastAlpha = qAlpha; }}
        fill = pal.top;
        if (fill !== lastFill) {{ ctx.fillStyle = fill; lastFill = fill; }}
        ctx.fillRect(tx + off, ty + off, sz, sz);
        continue;
      }}

      if (u < 0.72) {{
        var f = (u - 0.28) / 0.44;
        var veilAlpha = f < 0.14 ? (f / 0.14) : (f > 0.86 ? ((1 - f) / 0.14) : 1);
        if (veilAlpha > 0.02) {{
          qAlpha = veilAlpha >= 1 ? 1 : ((veilAlpha * 50 + 0.5) | 0) * 0.02;
          if (qAlpha !== lastAlpha) {{ ctx.globalAlpha = qAlpha; lastAlpha = qAlpha; }}
          if (flatBg !== lastFill) {{ ctx.fillStyle = flatBg; lastFill = flatBg; }}
          ctx.fillRect(tx, ty, tile, tile);
        }}
        var angle = f * Math.PI;
        var cs = Math.cos(angle);
        var sc = Math.max(0.16, Math.abs(cs));
        var cxMid = tx + tile * 0.5;
        var cyMid = ty + tile * 0.5;
        var fw, fh, fx, fy;
        if (t.axis === 0) {{
          fw = inner;
          fh = Math.max(1, Math.round(inner * sc));
          fx = tx + gap;
          fy = Math.round(cyMid - fh * 0.5);
        }} else {{
          fw = Math.max(1, Math.round(inner * sc));
          fh = inner;
          fx = Math.round(cxMid - fw * 0.5);
          fy = ty + gap;
        }}
        if (lastAlpha !== 1) {{ ctx.globalAlpha = 1; lastAlpha = 1; }}
        fill = f >= 0.5 ? pal.back : pal.top;
        if (fill !== lastFill) {{ ctx.fillStyle = fill; lastFill = fill; }}
        ctx.fillRect(fx, fy, fw, fh);
        continue;
      }}

      var r = (u - 0.72) / 0.28;
      var normS = t.dist / safeR;
      if (normS > 1) normS = 1;
      var setBoost = armGlow > 0 ? Math.max(0.75, 1 + armGlow * spiralVal * Math.max(0, 1 - Math.max(0, u - 0.85) / 0.20)) : 1;
      var targetTrail = Math.min(0.92, (normS * (0.72 + 0.28 * normS)) * 0.78 * t.trailWeight * setBoost * envFade);
      var settleAlpha = (1 - r) * 1.0 + r * targetTrail;
      if (settleAlpha < 0.03) continue;
      qAlpha = ((settleAlpha * 50 + 0.5) | 0) * 0.02;
      if (qAlpha !== lastAlpha) {{ ctx.globalAlpha = qAlpha; lastAlpha = qAlpha; }}
      fill = pal.back;
      if (fill !== lastFill) {{ ctx.fillStyle = fill; lastFill = fill; }}
      ctx.fillRect(tx + gap, ty + gap, inner, inner);
    }}
    ctx.globalAlpha = 1;
  }}

  function renderWavePatternTo(canvas, dir, cx, cy, vw, vh, dpr, targetDark) {{
    canvas.width = Math.max(1, Math.round(vw * dpr));
    canvas.height = Math.max(1, Math.round(vh * dpr));
    var ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, vw, vh);

    var isPx = getStyle() === 'pixel';
    if (typeof ctx.createConicGradient === 'function') {{
      var eg = ctx.createConicGradient(0.25, cx, cy);
      if (dir === 'to-dark') {{
        eg.addColorStop(0.0, 'rgba(108, 155, 242, 0.86)');
        eg.addColorStop(0.28, 'rgba(147, 118, 242, 0.78)');
        eg.addColorStop(0.56, 'rgba(210, 232, 255, 0.84)');
        eg.addColorStop(0.82, 'rgba(24, 34, 64, 0.72)');
        eg.addColorStop(1.0, 'rgba(108, 155, 242, 0.86)');
      }} else {{
        eg.addColorStop(0.0, 'rgba(255, 251, 234, 0.92)');
        eg.addColorStop(0.28, 'rgba(245, 191, 78, 0.84)');
        eg.addColorStop(0.56, 'rgba(236, 112, 82, 0.76)');
        eg.addColorStop(0.82, 'rgba(126, 174, 255, 0.62)');
        eg.addColorStop(1.0, 'rgba(255, 251, 234, 0.92)');
      }}
      ctx.fillStyle = eg;
    }} else {{
      var elg = ctx.createLinearGradient(0, 0, vw, vh);
      if (dir === 'to-dark') {{
        elg.addColorStop(0, 'rgba(108, 155, 242, 0.84)');
        elg.addColorStop(0.5, 'rgba(147, 118, 242, 0.78)');
        elg.addColorStop(1, 'rgba(210, 232, 255, 0.84)');
      }} else {{
        elg.addColorStop(0, 'rgba(255, 251, 234, 0.90)');
        elg.addColorStop(0.5, 'rgba(245, 191, 78, 0.82)');
        elg.addColorStop(1, 'rgba(236, 112, 82, 0.76)');
      }}
      ctx.fillStyle = elg;
    }}
    ctx.fillRect(0, 0, vw, vh);

    if (isPx) {{
      var spPitch = vw <= 640 ? 10 : 12;
      var spCols = Math.ceil(vw / spPitch);
      var spRows = Math.ceil(vh / spPitch);
      var spBayer = [0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5];
      var spPal = dir === 'to-dark'
        ? ['#dceaff', '#6c9bf2', '#9d85f2', '#f7d674', '#1a243d']
        : ['#fffdf3', '#f5c451', '#ec6a52', '#ffe7a0', '#6c9bf2'];
      for (var sr = 0; sr < spRows; sr++) {{
        for (var sc = 0; sc < spCols; sc++) {{
          var spx = sc * spPitch;
          var spy = sr * spPitch;
          var sdx = (spx + spPitch * 0.5) - cx;
          var sdy = (spy + spPitch * 0.5) - cy;
          var sWave = Math.sin(Math.atan2(sdy, sdx) * 8 + Math.hypot(sdx, sdy) * 0.04) * 2.2;
          var sScore = spBayer[((sr & 3) << 2) | (sc & 3)] + sWave;
          if (sScore < 7.5) continue;
          var sh = ((sc * 73856093) ^ (sr * 19349663)) >>> 0;
          ctx.fillStyle = spPal[sh % spPal.length];
          if (sScore > 12.8) {{
            var big = Math.max(4, spPitch - 4);
            var boff = Math.floor((spPitch - big) * 0.5);
            ctx.globalAlpha = 0.90;
            ctx.fillRect(spx + boff, spy + boff, big, big);
          }} else {{
            var sxOff = (sh & 3) + 1;
            var syOff = ((sh >> 2) & 3) + 1;
            ctx.globalAlpha = 0.78;
            ctx.fillRect(spx + sxOff, spy + syOff, 4, 4);
          }}
        }}
      }}
      ctx.globalAlpha = 1;
    }}
  }}

  function paintWaveCanvas(dir, cx, cy, vw, vh, targetDark) {{
    if (!vtCanvas) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    renderWavePatternTo(vtCanvas, dir, cx, cy, vw, vh, dpr, targetDark);
  }}

  function runReactorTransition(mySeq, dir, cx, cy, vw, vh, targetDark, anchorX, anchorY, tileOverride, applyDomFn) {{
    var rootEl = document.documentElement;
    var isRetract = dir === 'to-mira';
    var dur = isRetract ? 1580 : 1680;
    var easeCss = isRetract ? 'cubic-bezier(0.26, 0.08, 0.24, 1)' : 'cubic-bezier(0.28, 0.08, 0.24, 1)';
    if (typeof document.startViewTransition === 'function' && vtCanvas && vtCanvas.getContext) {{
      try {{
        var rCtx = vtCanvas.getContext('2d');
        var dpr = 1;
        if (vtCanvas.width !== vw) vtCanvas.width = vw;
        if (vtCanvas.height !== vh) vtCanvas.height = vh;
        rCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
        var grid = getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
        randomizeReactorGrid(grid);
        applyCouplingPalette(grid, isRetract);
        prepareTrailCanvas(grid, targetDark, dpr);
        drawReactorFrame(rCtx, grid, 0, targetDark, isRetract);
        var vt = document.startViewTransition(function () {{
          if (mySeq !== transitionSeq) return;
          applyDomFn(true);
          rootEl.setAttribute('data-vt-wave', 'on');
        }});
        if (mySeq !== transitionSeq) {{
          try {{ vt.skipTransition(); }} catch (e) {{}}
          return;
        }}
        activeVt = vt;
        armVtWatchdog(mySeq, dur + 700);
        if (vt.ready) {{
          vt.ready.then(function () {{
            if (mySeq !== transitionSeq || activeVt !== vt || !grid) return;
            var rootKfs = buildRootClipKeyframes(grid, isRetract);
            var rootAnim;
            try {{
              rootAnim = rootEl.animate(rootKfs, {{
                duration: dur,
                delay: 30,
                easing: easeCss,
                fill: 'both',
                pseudoElement: isRetract ? '::view-transition-old(root)' : '::view-transition-new(root)'
              }});
            }} catch (err) {{
              cancelActiveWave();
              reconcileLogicalDom();
              return;
            }}
            activeRootAnim = rootAnim;
            var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
            if (iconEl && typeof iconEl.animate === 'function') {{
              var rotSign = isRetract ? -1 : 1;
              var spinDip = vw >= 1600 ? 0.16 : 0.09;
              var iconKfs = new Array(9);
              for (var ik = 0; ik <= 8; ik++) {{
                var f = ik / 8;
                var deg = (rotSign * 720 * f).toFixed(1);
                var sc = (1 - spinDip * Math.sin(Math.PI * f)).toFixed(4);
                iconKfs[ik] = {{ transform: 'rotate(' + deg + 'deg) scale(' + sc + ')', offset: f }};
              }}
              activeIconAnim = iconEl.animate(iconKfs, {{
                duration: dur,
                delay: 30,
                easing: easeCss,
                fill: 'both'
              }});
            }}
            var lastS = -1;
            var step = function () {{
              if (mySeq !== transitionSeq || activeVt !== vt) return;
              var timing = rootAnim.effect ? rootAnim.effect.getComputedTiming() : null;
              var prog = timing && typeof timing.progress === 'number' ? timing.progress : 0;
              var s = Math.max(0, Math.min(1, prog));
              if (Math.abs(s - lastS) > 1e-5) {{
                lastS = s;
                rCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
                drawReactorFrame(rCtx, grid, s, targetDark, isRetract);
              }}
              if (rootAnim.playState === 'paused' || (s < 1 && rootAnim.playState !== 'finished' && rootAnim.playState !== 'idle')) {{
                reactorRaf = window.requestAnimationFrame(step);
              }} else {{
                reactorRaf = null;
              }}
            }};
            reactorRaf = window.requestAnimationFrame(step);
          }}).catch(function () {{
            if (mySeq === transitionSeq && activeVt === vt) {{
              cancelActiveWave();
              reconcileLogicalDom();
            }}
          }});
        }}
        if (vt.finished) {{
          vt.finished.catch(function () {{}}).then(function () {{
            cleanupCompletedVt(mySeq, vt);
          }});
        }}
        return;
      }} catch (e) {{
        cancelActiveWave();
        reconcileLogicalDom();
      }}
    }}

    if (vtCanvas && vtCanvas.getContext) {{
      var fCtx = vtCanvas.getContext('2d');
      var fDpr = 1;
      if (vtCanvas.width !== vw) vtCanvas.width = vw;
      if (vtCanvas.height !== vh) vtCanvas.height = vh;
      var fGrid = getOrBuildReactorGrid(cx, cy, vw, vh, anchorX, anchorY, tileOverride);
      randomizeReactorGrid(fGrid);
      applyCouplingPalette(fGrid, isRetract);
      prepareTrailCanvas(fGrid, targetDark, fDpr);
      rootEl.setAttribute('data-vt-wave', 'fallback');
      var fDur = isRetract ? 1450 : 1550;
      var swapAt = isRetract ? 0.56 : 0.44;
      var swapped = false;
      var t0 = performance.now();
      armVtWatchdog(mySeq, fDur + 700);
      var drawFallback = function (now) {{
        if (mySeq !== transitionSeq) return;
        var rawT = Math.min(1, Math.max(0, (now - t0) / fDur));
        var eased = rawT < 0.5 ? 4 * rawT * rawT * rawT : 1 - Math.pow(-2 * rawT + 2, 3) / 2;
        if (!swapped && eased >= swapAt) {{
          swapped = true;
          flashThemeTransition();
          applyDomFn(false);
        }}
        syncStyleIconSpin(eased, isRetract);
        fCtx.setTransform(fDpr, 0, 0, fDpr, 0, 0);
        drawReactorFrame(fCtx, fGrid, eased, targetDark, isRetract);
        if (rawT < 1) {{
          fallbackRaf = window.requestAnimationFrame(drawFallback);
        }} else {{
          cleanupCompletedVt(mySeq, null);
        }}
      }};
      fallbackRaf = window.requestAnimationFrame(drawFallback);
      return;
    }}

    flashThemeTransition();
    applyDomFn(false);
    reconcileLogicalDom();
  }}

  function runDimensionTransition(dir, originEl, targetDark, needsTransitionFn, applyDomFn) {{
    var rootEl = document.documentElement;
    var hadActive = cancelActiveWave();
    var mySeq = transitionSeq;

    function launch() {{
      if (mySeq !== transitionSeq) return;
      if (typeof cancelJumpSnap === 'function') cancelJumpSnap();
      else rootEl.classList.remove('cv-jumping');
      if (typeof needsTransitionFn === 'function' && !needsTransitionFn()) {{
        reconcileLogicalDom();
        return;
      }}
      if (prefersReduced) {{
        applyDomFn(false);
        reconcileLogicalDom();
        return;
      }}

      var vw = rootEl.clientWidth || window.innerWidth || 1280;
      var vh = rootEl.clientHeight || window.innerHeight || 800;
      var cx = Number((vw / 2).toFixed(1));
      var cy = Number((vh / 2).toFixed(1));
      var anchorX = null;
      var anchorY = null;
      var tileOverride = 0;

      rootEl.setAttribute('data-vt-dir', dir);

      if (dir === 'to-pixel' || dir === 'to-mira') {{
        var iconEl = styleToggleBtn ? styleToggleBtn.querySelector('.style-px-icon') : null;
        var sqEl = iconEl ? iconEl.querySelector('.st-sq') : null;
        if (iconEl && iconEl.getBoundingClientRect) {{
          var ir = iconEl.getBoundingClientRect();
          if (ir.width > 0 && ir.height > 0) {{
            cx = Number((ir.left + ir.width / 2).toFixed(1));
            cy = Number((ir.top + ir.height / 2).toFixed(1));
            anchorX = ir.left - 1;
            anchorY = ir.top - 1;
          }}
        }}
        if (sqEl && sqEl.getBoundingClientRect) {{
          var sr = sqEl.getBoundingClientRect();
          if (sr.width >= 5) {{
            tileOverride = Math.round(sr.width) + 2;
          }}
        }}
        if (anchorX === null && originEl && originEl.getBoundingClientRect) {{
          var fallbackRect = originEl.getBoundingClientRect();
          if (fallbackRect.width > 0 && fallbackRect.height > 0) {{
            cx = Number((fallbackRect.left + fallbackRect.width / 2).toFixed(1));
            cy = Number((fallbackRect.top + fallbackRect.height / 2).toFixed(1));
          }}
        }}
        var rPx = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + 24;
        rootEl.style.setProperty('--vt-x', cx + 'px');
        rootEl.style.setProperty('--vt-y', cy + 'px');
        rootEl.style.setProperty('--vt-r', rPx + 'px');
        runReactorTransition(mySeq, dir, cx, cy, vw, vh, targetDark, anchorX, anchorY, tileOverride, applyDomFn);
        return;
      }}

      var measureEl = originEl;
      if (originEl && originEl.parentElement && originEl.parentElement.classList && originEl.parentElement.classList.contains('haptic-host')) {{
        measureEl = originEl.parentElement;
      }}
      if (measureEl && measureEl.getBoundingClientRect) {{
        var rect = measureEl.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {{
          cx = Number((rect.left + rect.width / 2).toFixed(1));
          cy = Number((rect.top + rect.height / 2).toFixed(1));
        }}
      }}
      var maxR = Math.ceil(Math.hypot(Math.max(cx, vw - cx), Math.max(cy, vh - cy))) + 24;
      rootEl.style.setProperty('--vt-x', cx + 'px');
      rootEl.style.setProperty('--vt-y', cy + 'px');
      rootEl.style.setProperty('--vt-r', maxR + 'px');

      if (typeof document.startViewTransition === 'function') {{
        try {{
          var vt = document.startViewTransition(function () {{
            if (mySeq !== transitionSeq) return;
            applyDomFn(true);
            rootEl.setAttribute('data-vt-wave', 'on');
            var cvRect = vtCanvas ? vtCanvas.getBoundingClientRect() : null;
            var cw = cvRect && cvRect.width > 0 ? cvRect.width : vw;
            var ch = cvRect && cvRect.height > 0 ? cvRect.height : vh;
            var lcx = Number((cx - (cvRect ? cvRect.left : 0)).toFixed(1));
            var lcy = Number((cy - (cvRect ? cvRect.top : 0)).toFixed(1));
            rootEl.style.setProperty('--vt-x', lcx + 'px');
            rootEl.style.setProperty('--vt-y', lcy + 'px');
            paintWaveCanvas(dir, lcx, lcy, cw, ch, targetDark);
          }});
          if (mySeq !== transitionSeq) {{
            try {{ vt.skipTransition(); }} catch (e) {{}}
            return;
          }}
          activeVt = vt;
          armVtWatchdog(mySeq, 1500);
          if (vt.ready && vt.ready.catch) {{
            vt.ready.catch(function () {{
              if (mySeq === transitionSeq && activeVt === vt) {{
                cancelActiveWave();
                reconcileLogicalDom();
              }}
            }});
          }}
          if (vt.finished) {{
            vt.finished.catch(function () {{}}).then(function () {{
              cleanupCompletedVt(mySeq, vt);
            }});
          }}
          return;
        }} catch (e) {{
          cancelActiveWave();
          reconcileLogicalDom();
        }}
      }}

      if (vtCanvas && vtCanvas.getContext) {{
        var dpr = Math.min(window.devicePixelRatio || 1, 2);
        vtCanvas.width = Math.max(1, Math.round(vw * dpr));
        vtCanvas.height = Math.max(1, Math.round(vh * dpr));
        if (!offWaveCanvas) offWaveCanvas = document.createElement('canvas');
        renderWavePatternTo(offWaveCanvas, dir, cx, cy, vw, vh, dpr, targetDark);

        var ctx = vtCanvas.getContext('2d');
        if (ctx) {{
          rootEl.setAttribute('data-vt-wave', 'fallback');
          var isThemeWave = dir === 'to-dark' || dir === 'to-light';
          var dur = isThemeWave ? 640 : 860;
          var swapped = false;
          var t0 = performance.now();
          var bandIn = 108;
          var bandOut = 22;
          armVtWatchdog(mySeq, dur + 500);
          var drawStep = function (now) {{
            if (mySeq !== transitionSeq) return;
            var rawT = Math.min(1, Math.max(0, (now - t0) / dur));
            var eased = isThemeWave
              ? (1 - Math.pow(1 - rawT, 3))
              : (rawT < 0.5 ? 4 * rawT * rawT * rawT : 1 - Math.pow(-2 * rawT + 2, 3) / 2);
            if (!swapped && rawT >= 0.36) {{
              swapped = true;
              flashThemeTransition();
              applyDomFn(false);
            }}
            var r = eased * 1.18 * maxR;
            var rOuter = Math.max(2, r + bandOut);
            var rInner = Math.max(0, r - bandIn);
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.globalCompositeOperation = 'source-over';
            ctx.clearRect(0, 0, vw, vh);
            ctx.globalAlpha = rawT > 0.84 ? Math.max(0, 1 - (rawT - 0.84) / 0.16) : 1;
            ctx.drawImage(offWaveCanvas, 0, 0, vw, vh);
            ctx.globalCompositeOperation = 'destination-in';
            var maskGrad = ctx.createRadialGradient(cx, cy, rInner, cx, cy, rOuter);
            if (isThemeWave) {{
              maskGrad.addColorStop(0, 'rgba(0, 0, 0, 0)');
              maskGrad.addColorStop(0.24, 'rgba(0, 0, 0, 0.45)');
              maskGrad.addColorStop(0.44, 'rgba(0, 0, 0, 0)');
              maskGrad.addColorStop(0.72, 'rgba(0, 0, 0, 1)');
              maskGrad.addColorStop(0.88, 'rgba(0, 0, 0, 1)');
              maskGrad.addColorStop(1, 'rgba(0, 0, 0, 0)');
            }} else {{
              maskGrad.addColorStop(0, 'rgba(0, 0, 0, 0)');
              maskGrad.addColorStop(0.55, 'rgba(0, 0, 0, 1)');
              maskGrad.addColorStop(0.84, 'rgba(0, 0, 0, 1)');
              maskGrad.addColorStop(1, 'rgba(0, 0, 0, 0)');
            }}
            ctx.fillStyle = maskGrad;
            ctx.fillRect(0, 0, vw, vh);
            ctx.globalAlpha = 1;

            if (rawT < 1) {{
              fallbackRaf = window.requestAnimationFrame(drawStep);
            }} else {{
              cleanupCompletedVt(mySeq, null);
            }}
          }};
          fallbackRaf = window.requestAnimationFrame(drawStep);
          return;
        }}
      }}

      flashThemeTransition();
      applyDomFn(false);
      reconcileLogicalDom();
    }}

    if (hadActive) {{
      deferredVtTimer = window.setTimeout(function () {{
        deferredVtTimer = null;
        deferredVtRaf = window.requestAnimationFrame(function () {{
          deferredVtRaf = null;
          launch();
        }});
      }}, 60);
    }} else {{
      launch();
    }}
  }}

  function setPageStyle(nextStyle, originEl) {{
    var normalized = nextStyle === 'pixel' ? 'pixel' : 'mira';
    if (normalized === logicalStyle) return;
    logicalStyle = normalized;
    var dir = normalized === 'pixel' ? 'to-pixel' : 'to-mira';
    runDimensionTransition(
      dir,
      originEl || styleToggleBtn,
      logicalDark,
      function () {{ return getStyle() !== logicalStyle; }},
      function (usedVt) {{
        applyStyleDomSync(logicalStyle, !!usedVt);
        applyThemeDomSync(logicalDark, false);
      }}
    );
  }}
  updateStyleControl();
  if (styleToggleBtn) {{
    styleToggleBtn.addEventListener('click', function () {{
      triggerHaptic(10, styleToggleBtn);
      setPageStyle(logicalStyle === 'pixel' ? 'mira' : 'pixel', styleToggleBtn);
    }});
    styleToggleBtn.addEventListener('pointerenter', prewarmStyleTransition, {{ passive: true }});
  }}
  if (!prewarmScheduled && !prefersReduced) {{
    prewarmScheduled = true;
    if (typeof window.requestIdleCallback === 'function') {{
      window.requestIdleCallback(prewarmStyleTransition, {{ timeout: 1200 }});
    }} else {{
      window.setTimeout(prewarmStyleTransition, 650);
    }}
  }}
  syncPixelImages();

  var themeToggleBtn = document.getElementById('theme-toggle');
  var coinFlipTimer = null;
  function updateThemeControl() {{
    if (!themeToggleBtn) return;
    var dark = isDark();
    var nextLabel = dark ? '切换为浅色主题' : '切换为深色主题';
    themeToggleBtn.setAttribute('aria-pressed', dark ? 'true' : 'false');
    themeToggleBtn.setAttribute('aria-label', nextLabel);
    themeToggleBtn.setAttribute('title', nextLabel);
  }}
  function triggerCoinFlip(nextDark) {{
    if (!themeToggleBtn || prefersReduced) return;
    themeToggleBtn.classList.remove('is-flipping-dark', 'is-flipping-light');
    void themeToggleBtn.offsetWidth;
    themeToggleBtn.classList.add(nextDark ? 'is-flipping-dark' : 'is-flipping-light');
    if (coinFlipTimer) clearTimeout(coinFlipTimer);
    coinFlipTimer = setTimeout(function () {{
      themeToggleBtn.classList.remove('is-flipping-dark', 'is-flipping-light');
    }}, 500);
  }}
  function setDarkTheme(dark, originEl) {{
    var nextDark = !!dark;
    if (nextDark === logicalDark) return;
    logicalDark = nextDark;
    runDimensionTransition(
      nextDark ? 'to-dark' : 'to-light',
      originEl || themeToggleBtn,
      nextDark,
      function () {{ return isDark() !== logicalDark; }},
      function (usedVt) {{
        applyThemeDomSync(logicalDark, !usedVt);
        applyStyleDomSync(logicalStyle, !!usedVt);
      }}
    );
  }}
  updateThemeControl();
  if (themeToggleBtn) {{
    themeToggleBtn.addEventListener('click', function () {{
      triggerHaptic(10, themeToggleBtn);
      setDarkTheme(!logicalDark, themeToggleBtn);
    }});
  }}
  document.addEventListener('click', function (e) {{
    if (!(activeVt || deferredVtTimer || deferredVtRaf || document.documentElement.hasAttribute('data-vt-dir') || document.documentElement.hasAttribute('data-vt-wave'))) return;
    if (e.target !== document.documentElement && e.target !== document.body) return;
    var x = e.clientX;
    var y = e.clientY;
    if (typeof x !== 'number' || typeof y !== 'number') return;
    var hitRect = function (btn) {{
      if (!btn || !btn.getBoundingClientRect) return false;
      var r = btn.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && x >= r.left - 2 && x <= r.right + 2 && y >= r.top - 2 && y <= r.bottom + 2;
    }};
    if (hitRect(styleToggleBtn)) {{
      e.preventDefault();
      e.stopPropagation();
      triggerHaptic(10, styleToggleBtn);
      setPageStyle(logicalStyle === 'pixel' ? 'mira' : 'pixel', styleToggleBtn);
    }} else if (hitRect(themeToggleBtn)) {{
      e.preventDefault();
      e.stopPropagation();
      triggerHaptic(10, themeToggleBtn);
      setDarkTheme(!logicalDark, themeToggleBtn);
    }}
  }}, true);

  // Topbar scroll state + progress bar + ChatGPT-style minimap TOC
  var topbar = document.getElementById('topbar');
  var progressBar = document.getElementById('read-progress-bar');
  var turnSections = Array.prototype.slice.call(document.querySelectorAll('.msg-user-wrap[id]'));
  var ticksWrap = document.getElementById('minimap-ticks');
  var ticks = Array.prototype.slice.call(document.querySelectorAll('.minimap-tick'));
  var popover = document.getElementById('minimap-popover');
  var popTitle = document.getElementById('minimap-pop-title');
  var popExcerpt = document.getElementById('minimap-pop-excerpt');
  var popIcon = document.getElementById('minimap-pop-icon');
  var popMeta = document.getElementById('minimap-pop-meta');
  var popBm = document.getElementById('minimap-pop-bm');

  var FOOTER_ICONS = {{
    visual: '<svg class="icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><rect x="7" y="10" width="3" height="7" rx="1"/><rect x="12" y="6" width="3" height="11" rx="1"/><rect x="17" y="13" width="3" height="4" rx="1"/></svg><svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges"><rect x="2" y="2" width="2" height="12"/><rect x="2" y="12" width="12" height="2"/><rect x="5" y="7" width="2" height="4"/><rect x="8" y="4" width="2" height="7"/><rect x="11" y="9" width="2" height="2"/></svg>',
    image: '<svg class="icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 15l-5-5L5 20"/></svg><svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges"><rect x="2" y="3" width="12" height="2"/><rect x="2" y="11" width="12" height="2"/><rect x="2" y="5" width="2" height="6"/><rect x="12" y="5" width="2" height="6"/><rect x="5" y="6" width="2" height="2"/><rect x="7" y="8" width="2" height="2"/><rect x="9" y="7" width="2" height="3"/></svg>',
    code: '<svg class="icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg><svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges"><rect x="5" y="4" width="2" height="2"/><rect x="3" y="6" width="2" height="4"/><rect x="5" y="10" width="2" height="2"/><rect x="9" y="4" width="2" height="2"/><rect x="11" y="6" width="2" height="4"/><rect x="9" y="10" width="2" height="2"/></svg>',
    turn: '<svg class="icon-modern" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8M12 3a13.5 13.5 0 0 1 0 18M12 3a13.5 13.5 0 0 0 0 18"/></svg><svg class="icon-pixel" width="16" height="16" viewBox="0 0 16 16" fill="currentColor" shape-rendering="crispEdges"><rect x="2" y="3" width="12" height="2"/><rect x="2" y="5" width="2" height="6"/><rect x="12" y="5" width="2" height="6"/><rect x="2" y="11" width="4" height="2"/><rect x="7" y="11" width="7" height="2"/><rect x="4" y="13" width="2" height="2"/><rect x="6" y="7" width="4" height="2"/></svg>'
  }};

  var bmKey = 'orca-share-bm:' + (location.pathname || '/');
  var bookmarked = {{}};
  try {{
    var savedBm = JSON.parse(localStorage.getItem(bmKey) || '[]');
    if (Array.isArray(savedBm)) {{
      for (var bi = 0; bi < savedBm.length; bi++) {{
        bookmarked[String(savedBm[bi])] = true;
      }}
    }}
  }} catch (e) {{}}
  for (var tk = 0; tk < ticks.length; tk++) {{
    var tid = ticks[tk].getAttribute('data-target') || '';
    if (bookmarked[tid]) ticks[tk].setAttribute('data-bookmarked', 'true');
  }}

  var activeIdx = 0;
  var hoveredIdx = null;
  var hideTimer = null;

  function applyMinimapWave(focusIdx) {{
    if (!ticks.length) return;
    for (var i = 0; i < ticks.length; i++) {{
      var d = Math.min(3, Math.abs(i - focusIdx));
      ticks[i].setAttribute('data-dist', String(d));
    }}
  }}

  function openPopoverForTick(tick) {{
    if (!tick || !popover) return;
    var wasOpen = popover.getAttribute('data-open') === 'true';
    var idx = Number(tick.getAttribute('data-idx') || 0);
    var targetId = tick.getAttribute('data-target') || '';
    hoveredIdx = idx;
    applyMinimapWave(idx);

    popTitle.textContent = tick.getAttribute('data-title') || '';
    popExcerpt.textContent = tick.getAttribute('data-excerpt') || '';
    var kind = tick.getAttribute('data-footer-kind') || 'turn';
    popIcon.innerHTML = FOOTER_ICONS[kind] || FOOTER_ICONS.turn;
    popMeta.textContent = tick.getAttribute('data-footer') || '';
    popBm.setAttribute('aria-pressed', bookmarked[targetId] ? 'true' : 'false');
    popover.setAttribute('data-current-target', targetId);

    var rect = tick.getBoundingClientRect();
    var popH = popover.offsetHeight || 156;
    var topPx = Math.round(rect.top + (rect.height / 2) - (popH / 2));
    var maxTop = Math.max(68, window.innerHeight - popH - 18);
    topPx = Math.max(68, Math.min(topPx, maxTop));
    if (!wasOpen) {{
      popover.classList.add('no-glide');
      popover.style.setProperty('--pop-y', topPx + 'px');
      void popover.offsetHeight;
      popover.classList.remove('no-glide');
    }} else {{
      popover.style.setProperty('--pop-y', topPx + 'px');
    }}
    popover.setAttribute('data-open', 'true');
  }}

  function hidePopover() {{
    if (!popover) return;
    popover.setAttribute('data-open', 'false');
    hoveredIdx = null;
    applyMinimapWave(activeIdx);
  }}

  function scheduleHidePopover() {{
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(hidePopover, 150);
  }}

  function cancelHidePopover() {{
    if (hideTimer) {{
      clearTimeout(hideTimer);
      hideTimer = null;
    }}
  }}

  var revealEls = Array.prototype.slice.call(document.querySelectorAll('.msg-user-wrap, .msg-assistant, .visual-card'));
  var revealObserver = null;

  function flushVisibleReveals(upToEl) {{
    var y = window.scrollY || document.documentElement.scrollTop || 0;
    var atBottom = y + window.innerHeight >= document.documentElement.scrollHeight - 4;
    var cutoff = upToEl
      ? (upToEl.getBoundingClientRect().top + window.innerHeight)
      : (atBottom ? Infinity : window.innerHeight * 0.96);
    for (var ri = 0; ri < revealEls.length; ri++) {{
      var rel = revealEls[ri];
      if (rel.getAttribute('data-reveal') === 'pending') {{
        if (rel.getBoundingClientRect().top <= cutoff) {{
          if (upToEl) {{
            rel.removeAttribute('data-reveal');
          }} else {{
            rel.setAttribute('data-reveal', 'done');
          }}
          if (revealObserver) revealObserver.unobserve(rel);
        }}
      }}
    }}
  }}

  if (!prefersReduced && 'IntersectionObserver' in window) {{
    revealObserver = new IntersectionObserver(function (entries) {{
      for (var ei = 0; ei < entries.length; ei++) {{
        if (entries[ei].isIntersecting) {{
          entries[ei].target.setAttribute('data-reveal', 'done');
          revealObserver.unobserve(entries[ei].target);
        }}
      }}
    }}, {{ rootMargin: '0px 0px -6% 0px', threshold: 0.01 }});
    for (var rv = 0; rv < revealEls.length; rv++) {{
      var rRect = revealEls[rv].getBoundingClientRect();
      if (rRect.top >= window.innerHeight * 0.94) {{
        revealEls[rv].setAttribute('data-reveal', 'pending');
        revealObserver.observe(revealEls[rv]);
      }}
    }}
  }}

  function triggerPulseClass(el, cls, ms) {{
    if (!el || prefersReduced) return;
    el.classList.remove(cls);
    void el.offsetWidth;
    el.classList.add(cls);
    clearTimeout(el._pulseTimer);
    el._pulseTimer = setTimeout(function () {{
      el.classList.remove(cls);
    }}, ms);
  }}

  var jumpSnapTimer = null;
  var jumpEndHandler = null;
  var jumpRaf = 0;
  function clearJumpWatchers() {{
    if (jumpSnapTimer) {{
      clearTimeout(jumpSnapTimer);
      jumpSnapTimer = null;
    }}
    if (jumpEndHandler) {{
      window.removeEventListener('scrollend', jumpEndHandler);
      jumpEndHandler = null;
    }}
    if (jumpRaf) {{
      window.cancelAnimationFrame(jumpRaf);
      jumpRaf = 0;
    }}
  }}
  function cancelJumpSnap() {{
    clearJumpWatchers();
    document.documentElement.classList.remove('cv-jumping');
  }}
  function stabilizeJump(targetEl) {{
    clearJumpWatchers();
    if (!targetEl || !targetEl.getBoundingClientRect) {{
      document.documentElement.classList.remove('cv-jumping');
      return;
    }}
    var frames = 0;
    var stableFrames = 0;
    function step() {{
      jumpRaf = 0;
      frames++;
      var top = targetEl.getBoundingClientRect().top;
      if (Math.abs(top - 76) > 2 && targetEl.scrollIntoView) {{
        var prevY = window.scrollY || document.documentElement.scrollTop || 0;
        targetEl.scrollIntoView({{ behavior: 'instant', block: 'start' }});
        var nextY = window.scrollY || document.documentElement.scrollTop || 0;
        if (Math.abs(nextY - prevY) < 1) {{
          stableFrames++;
        }} else {{
          stableFrames = 0;
        }}
      }} else {{
        stableFrames++;
      }}
      if (stableFrames >= 3 || frames >= 18) {{
        document.documentElement.classList.remove('cv-jumping');
        return;
      }}
      jumpRaf = window.requestAnimationFrame(step);
    }}
    jumpRaf = window.requestAnimationFrame(step);
  }}
  window.addEventListener('wheel', cancelJumpSnap, {{ passive: true }});
  window.addEventListener('touchstart', cancelJumpSnap, {{ passive: true }});

  function scrollToTurnId(targetId) {{
    if (!targetId) return;
    var el = document.getElementById(targetId);
    if (el) {{
      cancelJumpSnap();
      document.documentElement.classList.add('cv-jumping');
      flushVisibleReveals(el);
      var dist = Math.abs(el.getBoundingClientRect().top - 76);
      var useInstant = prefersReduced || dist > (window.innerHeight || 800) * 2.5;
      if (el.scrollIntoView) {{
        el.scrollIntoView({{ behavior: useInstant ? 'instant' : 'smooth', block: 'start' }});
      }}
      triggerPulseClass(el, 'just-jumped', 950);
      if (useInstant) {{
        stabilizeJump(el);
      }} else {{
        jumpEndHandler = function () {{ stabilizeJump(el); }};
        window.addEventListener('scrollend', jumpEndHandler, {{ once: true }});
        jumpSnapTimer = setTimeout(function () {{ stabilizeJump(el); }}, 1200);
      }}
    }}
  }}

  if (ticks.length && ticksWrap && popover) {{
    for (var ti = 0; ti < ticks.length; ti++) {{
      (function (tick) {{
        tick.addEventListener('mouseenter', function () {{
          cancelHidePopover();
          openPopoverForTick(tick);
        }});
        tick.addEventListener('focus', function () {{
          cancelHidePopover();
          openPopoverForTick(tick);
        }});
        tick.addEventListener('click', function () {{
          var tgt = tick.getAttribute('data-target') || '';
          scrollToTurnId(tgt);
          hidePopover();
        }});
      }})(ticks[ti]);
    }}
    ticksWrap.addEventListener('mouseleave', scheduleHidePopover);
    popover.addEventListener('mouseenter', cancelHidePopover);
    popover.addEventListener('mouseleave', scheduleHidePopover);
    popover.addEventListener('click', function (ev) {{
      if (ev.target && ev.target.closest && ev.target.closest('#minimap-pop-bm')) return;
      var tgt = popover.getAttribute('data-current-target') || '';
      scrollToTurnId(tgt);
      hidePopover();
    }});
    popBm.addEventListener('click', function (ev) {{
      ev.stopPropagation();
      triggerHaptic(10, popBm);
      var tgt = popover.getAttribute('data-current-target') || '';
      if (!tgt) return;
      var nextState = !bookmarked[tgt];
      if (nextState) bookmarked[tgt] = true;
      else delete bookmarked[tgt];
      popBm.setAttribute('aria-pressed', nextState ? 'true' : 'false');
      if (nextState) triggerPulseClass(popBm, 'popping', 360);
      for (var k = 0; k < ticks.length; k++) {{
        if (ticks[k].getAttribute('data-target') === tgt) {{
          ticks[k].setAttribute('data-bookmarked', nextState ? 'true' : 'false');
        }}
      }}
      try {{
        var arr = [];
        for (var key in bookmarked) {{
          if (Object.prototype.hasOwnProperty.call(bookmarked, key) && bookmarked[key]) arr.push(key);
        }}
        localStorage.setItem(bmKey, JSON.stringify(arr));
      }} catch (e) {{}}
    }});
  }}

  var mobilePrevBtn = document.getElementById('mobile-prev-turn');
  var mobileNextBtn = document.getElementById('mobile-next-turn');
  var NAV_ANCHOR_Y = 76;
  var NAV_TOL = 28;

  function findPrevUserTurn() {{
    if (!turnSections.length) return null;
    var match = null;
    for (var i = 0; i < turnSections.length; i++) {{
      if (turnSections[i].getBoundingClientRect().top < (NAV_ANCHOR_Y - NAV_TOL)) {{
        match = turnSections[i];
      }} else {{
        break;
      }}
    }}
    return match;
  }}

  function findNextUserTurn() {{
    if (!turnSections.length) return null;
    var y = window.scrollY || document.documentElement.scrollTop || 0;
    if (y + window.innerHeight >= document.documentElement.scrollHeight - 4) {{
      return null;
    }}
    for (var i = 0; i < turnSections.length; i++) {{
      var top = turnSections[i].getBoundingClientRect().top;
      if (top > (NAV_ANCHOR_Y + NAV_TOL)) {{
        if (i === 0 && top < window.innerHeight * 0.65 && turnSections.length > 1) {{
          return turnSections[1];
        }}
        return turnSections[i];
      }}
    }}
    return null;
  }}

  function updateMobileTurnNav() {{
    if (!mobilePrevBtn || !mobileNextBtn) return;
    mobilePrevBtn.disabled = !findPrevUserTurn();
    mobileNextBtn.disabled = !findNextUserTurn();
    if (mobilePrevBtn._hapticInput) mobilePrevBtn._hapticInput.disabled = mobilePrevBtn.disabled;
    if (mobileNextBtn._hapticInput) mobileNextBtn._hapticInput.disabled = mobileNextBtn.disabled;
  }}

  if (mobilePrevBtn) {{
    mobilePrevBtn.addEventListener('click', function () {{
      triggerHaptic(10, mobilePrevBtn);
      triggerPulseClass(mobilePrevBtn, 'nudging', 280);
      var target = findPrevUserTurn();
      if (target) scrollToTurnId(target.id);
    }});
  }}
  if (mobileNextBtn) {{
    mobileNextBtn.addEventListener('click', function () {{
      triggerHaptic(10, mobileNextBtn);
      triggerPulseClass(mobileNextBtn, 'nudging', 280);
      var target = findNextUserTurn();
      if (target) scrollToTurnId(target.id);
    }});
  }}

  var rafPending = false;
  function updateScrollState() {{
    rafPending = false;
    var y = window.scrollY || document.documentElement.scrollTop || 0;
    topbar.setAttribute('data-scrolled', y > 24 ? 'true' : 'false');
    var docH = document.documentElement.scrollHeight - window.innerHeight;
    var pct = docH > 0 ? Math.min(1, Math.max(0, y / docH)) : 0;
    lastReadPct = pct;
    progressBar.style.setProperty('--read-pct', pct.toFixed(4));
    progressBar.style.transform = 'scaleX(' + pct.toFixed(4) + ')';
    var trackW = (progressBar.parentElement && progressBar.parentElement.clientWidth) || window.innerWidth || 0;
    lastTrackW = trackW;
    var totalCells = Math.max(1, Math.ceil(trackW / 8));
    var litCells = pct <= 0.001 ? 0 : (pct >= 0.995 ? totalCells : Math.max(1, Math.round(pct * totalCells)));
    var pxWidth = litCells > 0 ? Math.min(trackW, litCells * 8 - 2) : 0;
    progressBar.style.setProperty('--read-px', pxWidth + 'px');

    if (turnSections.length && ticks.length) {{
      var foundIdx = 0;
      for (var t = 0; t < turnSections.length; t++) {{
        if (turnSections[t].getBoundingClientRect().top <= 140) {{
          foundIdx = t;
        }} else {{
          break;
        }}
      }}
      activeIdx = foundIdx;
      if (hoveredIdx === null) {{
        applyMinimapWave(activeIdx);
      }}
    }}
    updateMobileTurnNav();
    flushVisibleReveals(null);
  }}
  updateScrollState();
  window.addEventListener('resize', function () {{
    if (!rafPending) {{
      rafPending = true;
      window.requestAnimationFrame(updateScrollState);
    }}
  }}, {{ passive: true }});
  window.addEventListener('scroll', function () {{
    if (!rafPending) {{
      rafPending = true;
      window.requestAnimationFrame(updateScrollState);
    }}
  }}, {{ passive: true }});

  window.addEventListener('message', function (ev) {{
    if (!ev || !ev.data || ev.data.type !== 'orca-visual-size') return;
    var id = ev.data.id;
    var h = Number(ev.data.height);
    if (!id || !isFinite(h) || h <= 0) return;
    var frame = document.querySelector('iframe.visual-frame[data-visual-id="' + CSS.escape(id) + '"]');
    if (frame) frame.style.height = Math.min(Math.max(h + 8, 180), 4000) + 'px';
  }});
  var vFrames = document.querySelectorAll('iframe.visual-frame');
  for (var vf = 0; vf < vFrames.length; vf++) {{
    vFrames[vf].addEventListener('load', syncVisualThemes);
  }}

  // Clipboard helpers + Share link & summary + Code copy buttons
  function fallbackCopyText(text) {{
    try {{
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.top = '0';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      var ok = document.execCommand && document.execCommand('copy');
      document.body.removeChild(ta);
      return !!ok;
    }} catch (e) {{
      return false;
    }}
  }}

  function copyTextReliable(text) {{
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      return navigator.clipboard.writeText(text).then(function () {{ return true; }}, function () {{
        return fallbackCopyText(text);
      }});
    }}
    return Promise.resolve(fallbackCopyText(text));
  }}

  var shareBtn = document.getElementById('share-btn');
  var shareToast = document.getElementById('share-toast');
  var toastTimer = null;
  function showShareToast(msg, ms) {{
    if (!shareToast) return;
    shareToast.textContent = msg;
    shareToast.classList.add('open');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {{
      shareToast.classList.remove('open');
    }}, ms || 2000);
  }}

  function buildShareUrl() {{
    try {{
      var u = new URL(window.location.href);
      u.hash = '';
      var curStyle = getStyle();
      if (curStyle !== defStyle) u.searchParams.set('style', curStyle);
      else u.searchParams.delete('style');
      return u.toString();
    }} catch (e) {{
      return (window.location.href || '').split('#')[0];
    }}
  }}

  if (shareBtn) {{
    shareBtn.addEventListener('click', function () {{
      triggerHaptic(10, shareBtn);
      var cleanUrl = buildShareUrl();
      var shareTitle = shareBtn.getAttribute('data-share-title') || document.title || 'Session Share';
      var payload = shareTitle + '\\n' + cleanUrl;
      copyTextReliable(payload).then(function (ok) {{
        if (!ok) {{
          showShareToast('复制失败，请手动复制地址栏链接', 2200);
          return;
        }}
        shareBtn.setAttribute('data-copied', 'true');
        shareBtn.setAttribute('aria-label', '已复制会话标题与链接');
        showShareToast('已复制标题与链接', 2000);
        clearTimeout(shareBtn._shareTimer);
        shareBtn._shareTimer = setTimeout(function () {{
          shareBtn.removeAttribute('data-copied');
          shareBtn.setAttribute('aria-label', '复制会话标题与链接');
        }}, 1800);
      }});
    }});
  }}

  document.addEventListener('click', function (ev) {{
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-copy]') : null;
    if (!btn) return;
    var block = btn.closest('.code-block');
    var code = block ? block.querySelector('pre code') : null;
    if (!code) return;
    triggerHaptic(10, btn);
    var text = code.textContent || '';
    copyTextReliable(text).then(function (ok) {{
      if (!ok) return;
      var span = btn.querySelector('span');
      if (span) span.textContent = '已复制';
      btn.setAttribute('data-copied', 'true');
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(function () {{
        if (span) span.textContent = '复制';
        btn.removeAttribute('data-copied');
      }}, 1500);
    }});
  }});

  // Mobile/tablet TOC drawer
  var tocDrawer = document.getElementById('toc-drawer');
  var tocBackdrop = document.getElementById('toc-backdrop');
  var tocToggleBtn = document.getElementById('toc-toggle');
  function setToc(open) {{
    tocDrawer.classList.toggle('open', open);
    tocBackdrop.classList.toggle('open', open);
  }}
  tocToggleBtn.addEventListener('click', function () {{ triggerHaptic(10, tocToggleBtn); setToc(true); }});
  document.getElementById('toc-close').addEventListener('click', function () {{ setToc(false); }});
  tocBackdrop.addEventListener('click', function () {{ setToc(false); }});
  tocDrawer.addEventListener('click', function (ev) {{
    if (ev.target && ev.target.closest && ev.target.closest('a.toc-item')) setToc(false);
  }});

  attachIosHapticOverlay(mobilePrevBtn);
  attachIosHapticOverlay(mobileNextBtn);
  attachIosHapticOverlay(styleToggleBtn);
  attachIosHapticOverlay(shareBtn);
  attachIosHapticOverlay(themeToggleBtn);
  attachIosHapticOverlay(tocToggleBtn);
  attachIosHapticOverlay(popBm);
  updateMobileTurnNav();

  // Lightbox with gallery navigation
  var lb = document.getElementById('lightbox');
  var lbImg = document.getElementById('lightbox-img');
  var lbCounter = document.getElementById('lightbox-counter');
  var lbPrev = document.getElementById('lightbox-prev');
  var lbNext = document.getElementById('lightbox-next');
  document.querySelectorAll('.codex-toggle').forEach(function (button) {{
    button.addEventListener('click', function () {{
      var expanded = button.getAttribute('aria-expanded') !== 'true';
      button.setAttribute('aria-expanded', String(expanded));
      button.querySelector('span').textContent = expanded ? '收起图集' : '展开全部';
      button.nextElementSibling.scrollLeft = 0;
    }});
  }});
  var galleryItems = [];
  var galleryNodes = document.querySelectorAll('[data-lightbox-src], img.inline-img');
  for (var gi = 0; gi < galleryNodes.length; gi++) {{
    var gNode = galleryNodes[gi];
    var gSrc = gNode.getAttribute('data-lightbox-src') || gNode.getAttribute('src') || '';
    var gAlt = gNode.getAttribute('data-lightbox-alt') || gNode.getAttribute('alt') || '';
    if (gSrc) galleryItems.push({{ src: gSrc, alt: gAlt, node: gNode }});
  }}
  var currentLbIdx = 0;
  function showLbIndex(idx, dir) {{
    if (!galleryItems.length) return;
    currentLbIdx = (idx + galleryItems.length) % galleryItems.length;
    var cur = galleryItems[currentLbIdx];
    lbImg.classList.remove('slide-left', 'slide-right');
    if ((dir === -1 || dir === 1) && !prefersReduced) {{
      void lbImg.offsetWidth;
      lbImg.classList.add(dir === 1 ? 'slide-right' : 'slide-left');
    }}
    lbImg.src = cur.src;
    lbImg.alt = cur.alt;
    lbCounter.textContent = (currentLbIdx + 1) + ' / ' + galleryItems.length;
    var multi = galleryItems.length > 1;
    lbPrev.hidden = !multi;
    lbNext.hidden = !multi;
  }}
  function openLbForNode(targetNode, src, alt) {{
    var found = -1;
    for (var k = 0; k < galleryItems.length; k++) {{
      if (galleryItems[k].node === targetNode) {{ found = k; break; }}
    }}
    if (found === -1) {{
      galleryItems.push({{ src: src, alt: alt || '', node: targetNode }});
      found = galleryItems.length - 1;
    }}
    showLbIndex(found, 0);
    lb.classList.add('open');
  }}
  function closeLb() {{
    lb.classList.remove('open');
    lbImg.classList.remove('slide-left', 'slide-right');
    lbImg.src = '';
  }}
  document.addEventListener('click', function (ev) {{
    var tile = ev.target && ev.target.closest ? ev.target.closest('[data-lightbox-src]') : null;
    if (tile) {{
      openLbForNode(tile, tile.getAttribute('data-lightbox-src'), tile.getAttribute('data-lightbox-alt'));
      return;
    }}
    if (ev.target && ev.target.classList && ev.target.classList.contains('inline-img')) {{
      openLbForNode(ev.target, ev.target.getAttribute('src'), ev.target.getAttribute('alt'));
    }}
  }});
  lbPrev.addEventListener('click', function (ev) {{ ev.stopPropagation(); showLbIndex(currentLbIdx - 1, -1); }});
  lbNext.addEventListener('click', function (ev) {{ ev.stopPropagation(); showLbIndex(currentLbIdx + 1, 1); }});
  document.getElementById('lightbox-close').addEventListener('click', closeLb);
  lb.addEventListener('click', function (ev) {{ if (ev.target === lb) closeLb(); }});
  document.addEventListener('keydown', function (ev) {{
    if (ev.key === 'Escape') {{ closeLb(); setToc(false); hidePopover(); }}
    else if (lb.classList.contains('open') && galleryItems.length > 1) {{
      if (ev.key === 'ArrowLeft') showLbIndex(currentLbIdx - 1, -1);
      else if (ev.key === 'ArrowRight') showLbIndex(currentLbIdx + 1, 1);
    }}
  }});

  // Lightweight zero-CDN syntax highlight
  var KW = /\\b(async|await|break|case|catch|class|const|continue|def|default|elif|else|enum|export|extends|false|finally|for|from|function|if|import|in|interface|let|none|None|null|pass|raise|return|struct|switch|throw|true|True|False|try|type|typeof|var|while|with|yield)\\b/g;
  function highlightCode(el) {{
    var text = el.textContent || '';
    if (text.length > 24000) return;
    var tokenRe = /(#[^\\n]*|\\/\\/[^\\n]*|"(?:\\\\.|[^"\\\\])*"|'(?:\\\\.|[^'\\\\])*'|\\b\\d+(?:\\.\\d+)?\\b)/g;
    var frag = document.createDocumentFragment();
    var last = 0;
    var m;
    function appendKwText(chunk) {{
      var klast = 0, km;
      KW.lastIndex = 0;
      while ((km = KW.exec(chunk)) !== null) {{
        if (km.index > klast) frag.appendChild(document.createTextNode(chunk.slice(klast, km.index)));
        var s = document.createElement('span');
        s.className = 'hl-kw';
        s.textContent = km[0];
        frag.appendChild(s);
        klast = km.index + km[0].length;
      }}
      if (klast < chunk.length) frag.appendChild(document.createTextNode(chunk.slice(klast)));
    }}
    while ((m = tokenRe.exec(text)) !== null) {{
      if (m.index > last) appendKwText(text.slice(last, m.index));
      var tok = m[0];
      var span = document.createElement('span');
      if (tok[0] === '#' || tok.slice(0, 2) === '//') span.className = 'hl-com';
      else if (tok[0] === '"' || tok[0] === "'") span.className = 'hl-str';
      else span.className = 'hl-num';
      span.textContent = tok;
      frag.appendChild(span);
      last = m.index + tok.length;
    }}
    if (last < text.length) appendKwText(text.slice(last));
    el.textContent = '';
    el.appendChild(frag);
  }}
  var codes = document.querySelectorAll('.code-block pre code');
  for (var j = 0; j < codes.length; j++) {{
    var cls = codes[j].className || '';
    if (cls !== 'language-text') highlightCode(codes[j]);
  }}
}})();
</script>
</body>
</html>
"""
