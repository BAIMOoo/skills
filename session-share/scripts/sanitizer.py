"""Sanitize, filter, and redact Orca or T3 Code sessions prior to HTML rendering."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from models import ChatItem, RedactionReport, SessionDocument

VALID_MODES = ("clean", "standard", "full")

_ORCA_WRAPPER_BLOCK_RE = re.compile(
    r"^\s*\[Orca:[^\]]*\]\s*\r?\n<<<[\s\S]*?>>>\s*(?:\r?\n)*",
    re.MULTILINE,
)
_ORCA_WRAPPER_NESTED_BLOCK_RE = re.compile(
    r"^\s*\[Orca:[^\]]*\r?\n<<<[\s\S]*?>>>[\s\S]*?\]\s*(?:\r?\n)*",
)
_ORCA_WRAPPER_LINE_RE = re.compile(r"^\s*\[Orca:[^\r\n]+\]\s*(?:\r?\n)*")
_ORCA_FIRST_RUN_BLOCK_RE = re.compile(
    r"^\s*##\s+First\s+run\s*\r?\n[\s\S]*?Explain a feature when it comes up\.\s*(?:\r?\n)*",
    re.IGNORECASE,
)
_ORCA_CREATED_TRIGGER_RE = re.compile(
    r"^\s*Orca:\s*you were just created\.[\s\S]*$",
    re.IGNORECASE,
)
_ORCA_MEMORY_BLOCK_RE = re.compile(
    r"^\s*\[Your MEMORY\.md [^\]]+\]\s*(?:\r?\n)*(?:(?:(?:Added|Removed|Changed|Updated):\s*\r?\n)?<<<[\s\S]*?>>>\s*(?:\r?\n)*)*",
)
_ORCA_SOUL_BLOCK_RE = re.compile(
    r"^\s*\[Your SOUL\.md [^\]]+\][\s\S]*?(?=\r?\n\s*\[(?:Your MEMORY\.md|Orca:))",
)
_ORCA_SOUL_LINE_RE = re.compile(r"^\s*\[Your SOUL\.md [^\]]+\]\s*(?:\r?\n)*")
_ORCA_RESTART_PROMPT_RE = re.compile(
    r"^\s*Orca restarted\.\s+Resume the original unfinished user task\b",
    re.IGNORECASE,
)
_ORCA_TAB_META_RE = re.compile(
    r"^(?:orcaTabId|tabKind|orcaSessionId):\s*[^\r\n]+\s*(?:\r?\n)*",
    re.IGNORECASE,
)
_ORCA_INTERNAL_MAIL_RE = re.compile(
    r"^\s*(?:─{3,}|-{3,})\s*From:\s*(?:ORCA:|ORCA_SESSION_ID:|STRUCTWORKER_|BOT:|DISPATCH:)",
    re.IGNORECASE,
)
_USER_REQ_OPEN_RE = re.compile(r"^\s*<USER_REQUEST>\s*(?:\r?\n)*")
_USER_REQ_CLOSE_RE = re.compile(r"(?:\r?\n)*\s*</USER_REQUEST>\s*$")
_LEADING_IMAGE_TAG_RE = re.compile(r"^(?:\[Image #\d+\]\s*)+")
_TRAILING_IMAGE_TAG_RE = re.compile(r"(?:\s*\[Image #\d+\])+$")

_IPV4_RE = re.compile(
    r"(?<![0-9A-Za-z._])((?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3})(?![0-9.])"
)
_BENIGN_IPV4 = frozenset({"1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9", "114.114.114.114", "223.5.5.5", "223.6.6.6"})
_BENIGN_IPV4_PREFIXES = ("127.", "0.", "192.0.2.", "198.51.100.", "203.0.113.", "255.255.255.")
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+/-])([A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+))(?![A-Za-z0-9._%+-])"
)
_BENIGN_EMAIL_DOMAINS = frozenset(
    {"example.com", "example.org", "example.net", "localhost", "test.com", "test.local", "users.noreply.github.com"}
)

_MD_FILE_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\((file:///[^)\s]+)\)")
_MD_ITEM_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(item:(\d+)\)")

_REDACTION_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "PRIVATE_KEY",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED:PRIVATE_KEY]",
    ),
    (
        "API_KEY",
        re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b"),
        "[REDACTED:API_KEY]",
    ),
    (
        "GITHUB_TOKEN",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b"),
        "[REDACTED:GITHUB_TOKEN]",
    ),
    (
        "AWS_KEY",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "[REDACTED:AWS_KEY]",
    ),
    (
        "GOOGLE_API_KEY",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        "[REDACTED:GOOGLE_API_KEY]",
    ),
    (
        "SLACK_TOKEN",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b"),
        "[REDACTED:SLACK_TOKEN]",
    ),
    (
        "BEARER_TOKEN",
        re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/-]{20,}=*", re.IGNORECASE),
        r"\1[REDACTED:BEARER_TOKEN]",
    ),
    (
        "JWT",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED:JWT]",
    ),
    (
        "URL_CREDENTIAL",
        re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@"),
        r"\1\2:[REDACTED:PASSWORD]@",
    ),
    (
        "LOCAL_HOME_PATH",
        re.compile(
            r"(?:[A-Za-z]:\\\\Users\\\\[^\\\\/\s\"'`]+|[A-Za-z]:\\Users\\[^\\/\s\"'`]+|[A-Za-z]:/Users/[^\\/\s\"'`]+|/Users/[^/\s\"'`]+|/home/[^/\s\"'`]+)"
        ),
        "~",
    ),
]


def strip_orca_wrappers(text: str, report: RedactionReport) -> str:
    """Strip Orca-injected wrapper blocks from user messages."""
    if not text:
        return ""
    out = text
    if _USER_REQ_OPEN_RE.search(out):
        out = _USER_REQ_OPEN_RE.sub("", out, count=1)
        out = _USER_REQ_CLOSE_RE.sub("", out, count=1)

    changed = True
    while changed:
        changed = False
        for pat in (
            _ORCA_WRAPPER_BLOCK_RE,
            _ORCA_WRAPPER_NESTED_BLOCK_RE,
            _ORCA_WRAPPER_LINE_RE,
            _ORCA_FIRST_RUN_BLOCK_RE,
            _ORCA_CREATED_TRIGGER_RE,
            _ORCA_SOUL_BLOCK_RE,
            _ORCA_SOUL_LINE_RE,
            _ORCA_MEMORY_BLOCK_RE,
            _ORCA_TAB_META_RE,
        ):
            new_out, n = pat.subn("", out, count=1)
            if n:
                report.stripped_system_wrappers += n
                out = new_out
                changed = True
                break

    return out.strip()


def neutralize_local_file_links(text: str) -> str:
    """Replace local file:/// links with safe inline code spans and tag Orca item links."""
    if not text:
        return ""

    def _replace_file_link(match: re.Match[str]) -> str:
        label = match.group(1).strip()
        raw_uri = match.group(2)
        parsed = urlparse(raw_uri)
        frag = f"#{parsed.fragment}" if parsed.fragment else ""
        path_part = unquote(parsed.path)
        base = Path(path_part).name if path_part else label
        if label and label != base and not label.startswith(("C:", "D:", "/", "~")):
            display = f"{label}"
        else:
            display = f"{base}{frag}" if frag and frag not in base else base
        return f"`{display}`"

    out = _MD_FILE_LINK_RE.sub(_replace_file_link, text)
    out = _MD_ITEM_LINK_RE.sub(r"[[orca-item:\2|\1]]", out)
    return out


def _redact_ipv4(text: str, report: RedactionReport) -> str:
    def _sub(match: re.Match[str]) -> str:
        ip = match.group(1)
        if ip in _BENIGN_IPV4 or ip.startswith(_BENIGN_IPV4_PREFIXES):
            return ip
        report.add("IP_ADDRESS", 1)
        return "[REDACTED:IP]"

    return _IPV4_RE.sub(_sub, text)


def _redact_emails(text: str, report: RedactionReport) -> str:
    def _sub(match: re.Match[str]) -> str:
        domain = match.group(2).lower()
        if domain in _BENIGN_EMAIL_DOMAINS:
            return match.group(0)
        if text[: match.start()].endswith("[REDACTED:PASSWORD]"):
            return match.group(0)
        report.add("EMAIL", 1)
        return "[REDACTED:EMAIL]"

    return _EMAIL_RE.sub(_sub, text)


def redact_text(text: str, report: RedactionReport) -> str:
    """Apply secret, IPv4, email, and local home-path redaction rules."""
    if not text or not report.enabled:
        return text
    out = text
    for category, pattern, replacement in _REDACTION_RULES:
        out, n = pattern.subn(replacement, out)
        report.add(category, n)
    out = _redact_ipv4(out, report)
    out = _redact_emails(out, report)
    return out


def _redact_json_value(value: Any, report: RedactionReport) -> Any:
    if isinstance(value, str):
        return redact_text(value, report)
    if isinstance(value, list):
        return [_redact_json_value(v, report) for v in value]
    if isinstance(value, dict):
        return {k: _redact_json_value(v, report) for k, v in value.items()}
    return value


def _should_keep_item(item: ChatItem, mode: str) -> bool:
    if item.kind == "context-clear":
        return True
    if item.kind == "message":
        if item.role in ("user", "assistant"):
            return True
        if item.role == "reasoning":
            return mode in ("standard", "full")
        return False
    if item.kind == "question":
        return True
    if item.kind == "tool-call":
        return mode in ("standard", "full")
    if item.kind in ("diff", "bot-item-note", "agent-handoff"):
        return mode == "full"
    return False


_SHARE_KEYWORDS = ("分享", "公网链接", "share", "session-share", "orca-session-share")
_SHARE_SCRIPT = "share_session.py"


def _user_words(item: ChatItem) -> str:
    """What the user typed, without the blocks Orca injects into user messages."""
    return strip_orca_wrappers(item.text, RedactionReport(enabled=False)).lower()


def _ran_share_script(turn: list[ChatItem]) -> bool:
    return any(
        it.kind == "tool-call" and _SHARE_SCRIPT in json.dumps(it.meta.get("input"), ensure_ascii=False, default=str)
        for it in turn
    )


def _strip_trailing_share_turn(items: list[ChatItem], report: RedactionReport) -> list[ChatItem]:
    """Drop the trailing user turn (e.g. 'share this session') when appropriate.

    At most one turn before it goes too: the "share this" -> "which part?"
    exchange, recognized by a share request the agent answered by running this
    skill. Without that, "from X to Y" would leave the page ending on it.
    """
    user_indices = [i for i, it in enumerate(items) if it.kind == "message" and it.role == "user"]
    if len(user_indices) <= 1:
        return items
    last_user_idx = user_indices[-1]
    tail = items[last_user_idx:]
    has_completed_assistant = any(
        it.kind == "message" and it.role == "assistant" and it.is_completed_turn and it.text.strip()
        for it in tail
    )
    looks_like_share = any(kw in _user_words(items[last_user_idx]) for kw in _SHARE_KEYWORDS)
    if has_completed_assistant and not looks_like_share:
        return items
    report.stripped_trailing_turns += 1
    if len(user_indices) > 2:
        prev_user_idx = user_indices[-2]
        if any(kw in _user_words(items[prev_user_idx]) for kw in _SHARE_KEYWORDS) and _ran_share_script(
            items[prev_user_idx:last_user_idx]
        ):
            report.stripped_trailing_turns += 1
            return items[:prev_user_idx]
    return items[:last_user_idx]


def sanitize_session(
    doc: SessionDocument,
    *,
    mode: str = "clean",
    redact: bool = True,
    strip_last_turn: bool = False,
    title_override: str | None = None,
) -> tuple[SessionDocument, RedactionReport]:
    """Filter, clean, and redact a SessionDocument according to export options."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}'. Choose from: {', '.join(VALID_MODES)}")

    report = RedactionReport(enabled=redact)
    out_doc = copy.deepcopy(doc)

    if title_override and title_override.strip():
        out_doc.title = title_override.strip()
    out_doc.title = redact_text(strip_orca_wrappers(out_doc.title, RedactionReport(enabled=False)), report)
    if out_doc.branch:
        out_doc.branch = redact_text(out_doc.branch, report)

    items = list(out_doc.items)
    if mode != "full":
        while True:
            user_indices = [
                i for i, it in enumerate(items) if it.kind == "message" and it.role == "user"
            ]
            if not user_indices:
                break
            last_u_idx = user_indices[-1]
            last_u_clean = strip_orca_wrappers(
                items[last_u_idx].text, RedactionReport(enabled=False)
            )
            if _ORCA_RESTART_PROMPT_RE.match(last_u_clean):
                report.stripped_system_wrappers += 1
                items = items[:last_u_idx]
            else:
                break
    if strip_last_turn:
        items = _strip_trailing_share_turn(items, report)

    silent_no_reply_user_indices: set[int] = set()
    if mode != "full":
        u_idxs = [i for i, it in enumerate(items) if it.kind == "message" and it.role == "user"]
        for pos, ui in enumerate(u_idxs):
            nxt_ui = u_idxs[pos + 1] if pos + 1 < len(u_idxs) else len(items)
            assts = [
                it
                for it in items[ui + 1 : nxt_ui]
                if it.kind == "message"
                and it.role == "assistant"
                and (it.text.strip() or it.images or it.visuals)
            ]
            if assts and all(
                a.text.strip() == "NO_REPLY" and not a.images and not a.visuals for a in assts
            ):
                silent_no_reply_user_indices.add(ui)

    cleaned_items: list[ChatItem] = []
    used_asset_ids: set[str] = set()
    used_visual_ids: set[str] = set()

    for idx, item in enumerate(items):
        if idx in silent_no_reply_user_indices:
            report.stripped_system_wrappers += 1
            continue
        if not _should_keep_item(item, mode):
            continue

        new_item = copy.deepcopy(item)
        if new_item.kind == "message":
            if new_item.role == "user":
                new_item.text = strip_orca_wrappers(new_item.text, report)
                if mode != "full" and (
                    _ORCA_INTERNAL_MAIL_RE.match(new_item.text)
                    or _ORCA_RESTART_PROMPT_RE.match(new_item.text)
                ):
                    report.stripped_system_wrappers += 1
                    continue
                if new_item.images:
                    new_item.text = _LEADING_IMAGE_TAG_RE.sub("", new_item.text).strip()
                    new_item.text = _TRAILING_IMAGE_TAG_RE.sub("", new_item.text).strip()
            elif new_item.role == "assistant":
                if new_item.text.strip() == "NO_REPLY" and not new_item.images and not new_item.visuals:
                    continue
            if new_item.role in ("user", "assistant"):
                new_item.text = neutralize_local_file_links(new_item.text)
            new_item.text = redact_text(new_item.text, report)

            if not new_item.text.strip() and not new_item.images and not new_item.visuals:
                continue

        elif new_item.kind == "tool-call":
            limit = 2000 if mode == "standard" else 12000
            txt = redact_text(new_item.text or "", report)
            if len(txt) > limit:
                txt = txt[:limit] + f"\n... [truncated {len(txt) - limit} chars]"
            new_item.text = txt
            new_item.meta = _redact_json_value(new_item.meta, report)

        elif new_item.kind == "diff":
            txt = redact_text(new_item.text or "", report)
            if len(txt) > 12000:
                txt = txt[:12000] + f"\n... [truncated {len(txt) - 12000} chars]"
            new_item.text = txt
            new_item.meta = _redact_json_value(new_item.meta, report)

        else:
            new_item.text = redact_text(new_item.text, report)
            new_item.meta = _redact_json_value(new_item.meta, report)

        for img in new_item.images:
            img.alt = redact_text(img.alt, report)
            used_asset_ids.add(img.asset_id)
        for vis in new_item.visuals:
            vis.title = redact_text(vis.title, report)
            used_visual_ids.add(vis.visual_id)

        cleaned_items.append(new_item)

    # Trim leading/trailing/consecutive context-clear dividers
    deduped_items: list[ChatItem] = []
    for it in cleaned_items:
        if it.kind == "context-clear":
            if not deduped_items or deduped_items[-1].kind == "context-clear":
                continue
        deduped_items.append(it)
    while deduped_items and deduped_items[-1].kind == "context-clear":
        deduped_items.pop()

    out_doc.items = deduped_items
    out_doc.assets = [a for a in out_doc.assets if a.asset_id in used_asset_ids]
    out_doc.visuals = [v for v in out_doc.visuals if v.visual_id in used_visual_ids]
    if not out_doc.title:
        out_doc.title = f"{out_doc.app or 'Orca'} Session {out_doc.session_id[:8]}"
    return out_doc, report


def summarize_session_stats(doc: SessionDocument) -> dict[str, int]:
    """Compute concise item/media counts for CLI output."""
    user_turns = sum(1 for it in doc.items if it.kind == "message" and it.role == "user")
    assistant_turns = sum(1 for it in doc.items if it.kind == "message" and it.role == "assistant")
    reasoning_count = sum(1 for it in doc.items if it.kind == "message" and it.role == "reasoning")
    tool_count = sum(1 for it in doc.items if it.kind == "tool-call")
    diff_count = sum(1 for it in doc.items if it.kind == "diff")
    return {
        "userTurns": user_turns,
        "assistantTurns": assistant_turns,
        "reasoningBlocks": reasoning_count,
        "toolCalls": tool_count,
        "diffs": diff_count,
        "images": len(doc.assets),
        "visuals": len(doc.visuals),
    }


def compact_tool_input(raw_input: Any) -> str:
    """Format a compact one-line summary for tool-call arguments."""
    if raw_input is None:
        return ""
    if isinstance(raw_input, dict):
        for preferred in ("command", "CommandLine", "Path", "path", "query", "Query", "url", "Url"):
            val = raw_input.get(preferred)
            if isinstance(val, str) and val.strip():
                one = " ".join(val.strip().splitlines())
                return one[:160] + ("…" if len(one) > 160 else "")
        try:
            s = json.dumps(raw_input, ensure_ascii=False)
        except Exception:
            s = str(raw_input)
        return s[:160] + ("…" if len(s) > 160 else "")
    s = str(raw_input).strip()
    return s[:160] + ("…" if len(s) > 160 else "")
