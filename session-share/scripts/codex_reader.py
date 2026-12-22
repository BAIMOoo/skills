"""Read local Codex rollout JSONL. Only public messages and typed activity metadata leave here."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlsplit

from models import AssetRef, ChatItem, SessionDocument, SessionSummary

_UUID = re.compile(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\.jsonl$", re.I)
_LOCAL_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(([^)\n]+)\)")
_WRAPPER = re.compile(
    r"^<(?:environment_context|permissions instructions|skill|app-context|turn_aborted|"
    r"send_user_message_question_reply|subagent_notification|collaboration_mode|"
    r"attachment|user_instructions|system-reminder|codex_internal)\b", re.I
)


def _home() -> Path:
    if os.getenv("CODEX_HOME"):
        return Path(os.environ["CODEX_HOME"]).expanduser()
    default = Path.home() / ".codex"
    official = Path.home() / ".codex-official"
    return official if not (default / "sessions").exists() and (official / "sessions").exists() else default


def _files() -> Iterator[tuple[str, Path]]:
    home = _home()
    for folder in ("sessions", "archived_sessions"):
        for path in (home / folder).rglob("rollout-*.jsonl"):
            match = _UUID.search(path.name)
            if match and path.is_file():
                yield match[1].lower(), path


def has_session(target: str) -> bool:
    key = target.lower()
    return bool(re.fullmatch(r"[a-f0-9-]{8,36}", key)) and any(s.startswith(key) for s, _ in _files())


def _resolve(target: str) -> tuple[str, Path]:
    if target == "current":
        target = os.getenv("CODEX_THREAD_ID", "").strip()
        if not target:
            raise ValueError("No CODEX_THREAD_ID. Use list --host codex and pass --session <id>.")
    if len(target) < 8:
        raise ValueError("Use at least 8 characters of the Codex thread ID.")
    matches = [(s, p) for s, p in _files() if s.startswith(target.lower())]
    if not matches:
        raise FileNotFoundError(f"Codex thread {target!r} not found under {_home()}. Check CODEX_HOME.")
    if len(matches) > 1:
        raise ValueError("Ambiguous Codex thread. Use a unique ID: " + ", ".join(s for s, _ in matches[:8]))
    return matches[0]


def _time(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value if value > 10**11 else value * 1000)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return 0


def _rows(path: Path) -> Iterator[tuple[int, dict]]:
    with path.open("rb") as stream:
        for n, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if not line.endswith(b"\n"):  # writer has not finished the last record
                    break
                raise ValueError(f"Invalid Codex JSONL record at line {n} of {path.name}") from None
            if isinstance(obj, dict):
                yield n, obj


def _user_text(text: str) -> str:
    text = text.strip()
    if text.startswith(("# Files mentioned by the user:", "# Context from my IDE setup:", "# Context from my IDE:")):
        split = re.split(r"(?m)^#{1,3} My request(?: for Codex)?:\s*", text, maxsplit=1)
        text = split[1] if len(split) > 1 else ""
    text = re.sub(r"(?m)^</?image(?: [^\n>]*)?>\s*$", "", text)
    return re.sub(r"\[(\$[\w:.-]+)\]\([^\n)]*SKILL\.md\)", r"\1", text).strip()


def _message(row: dict) -> tuple[str, str, list, str] | None:
    """Prefer response_item messages. Old event streams duplicate these in several formats."""
    p = row.get("payload") or {}
    primary = row.get("type") == "response_item" and p.get("type") == "message"
    if primary:
        role = p.get("role")
    elif row.get("type") == "event_msg":
        if p.get("type") == "item_completed":
            p = p.get("item") or {}
        role = {"UserMessage": "user", "AgentMessage": "assistant",
                "user_message": "user", "agent_message": "assistant"}.get(p.get("type"))
    else:
        return None
    if role not in ("user", "assistant") or p.get("channel") not in (None, "final", "commentary"):
        return None
    if p.get("phase") not in (None, "commentary", "final", "final_answer") or p.get("recipient") not in (None, "all"):
        return None
    parts = p.get("content") or []
    if isinstance(parts, str):
        parts = [{"type": "text", "text": parts}]
    text = "\n".join(c.get("text", "") for c in parts if isinstance(c, dict)
                     and c.get("type") in ("input_text", "output_text", "text")) or p.get("message") or ""
    if role == "user" and (_WRAPPER.match(text.strip()) or text.strip().startswith(
            ("# AGENTS.md instructions for ", "<INSTRUCTIONS>"))):
        return None
    text = _user_text(text) if role == "user" else text.strip()
    images = [c.get("image_url") or c.get("url") for c in parts if isinstance(c, dict)
              and c.get("type") in ("input_image", "image", "output_image")]
    if not primary:
        images += p.get("images") or []
    # Keep a question boundary even when only an expired attachment remains.
    if not images and (p.get("local_images") or any(
            isinstance(c, dict) and c.get("type") == "local_image" for c in parts)):
        images = [None]
    stream = "response" if primary else p.get("type")
    return (role, text, images, stream) if text or images else None


def list_codex_sessions(*, limit: int = 20, query: str | None = None) -> list[SessionSummary]:
    titles: dict[str, str] = {}
    index = _home() / "session_index.jsonl"
    if index.is_file():
        for _, row in _rows(index):
            if row.get("thread_name"):
                titles[row.get("id")] = str(row["thread_name"])
    sessions = []
    for sid, path in sorted(_files(), key=lambda pair: pair[1].stat().st_mtime, reverse=True):
        if len(sessions) >= limit:
            break
        title = titles.get(sid, "")
        needle = (query or "").casefold()
        if not title or needle not in (title + " " + sid).casefold():
            matched = needle in sid
            for _, row in _rows(path):
                msg = _message(row)
                if not msg or msg[0] != "user":
                    continue
                if not title:
                    title = msg[1][:120] or "[图片]"
                if matched or needle in msg[1].casefold():
                    matched = True
                    break
            if not matched:
                continue
        sessions.append(SessionSummary(sid, "openai", title or "Codex", "codex-rollout",
                                       updated_at=int(path.stat().st_mtime * 1000), host="codex"))
    return sessions


def _image(raw: bytes) -> AssetRef | None:
    # No remote fetches, SVGs or arbitrary files masquerading as images.
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
    elif raw.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
    elif raw[:6] in (b"GIF87a", b"GIF89a"):
        fmt = "gif"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        fmt = "webp"
    else:
        return None
    key = hashlib.sha256(raw).hexdigest()[:24]
    return AssetRef(key, "", f"assets/{key}.{fmt}", "图片", "image/" + fmt, len(raw), data=raw)


def _embedded(uri: Any) -> AssetRef | None:
    if not isinstance(uri, str) or not uri.startswith("data:image/"):
        return None
    head, _, body = uri.partition(",")
    if head.endswith(";base64"):
        try:
            return _image(base64.b64decode(body, validate=True))
        except (ValueError, binascii.Error):
            pass
    return None


def _norm(path: str) -> str:
    if path.startswith("file:"):
        path = urlsplit(path).path
    return re.sub(r"^/([A-Za-z]:/)", r"\1", unquote(path).replace("\\", "/"))


def _link_images(text: str, cwd: Path | None, viewed: dict[str, AssetRef], pics: list[AssetRef]) -> str:
    def replace(m: re.Match) -> str:
        label, target = m.groups()
        target = target.strip().strip("<>")
        if target.startswith(("https://", "http://")):
            return m[0]
        name = _norm(target)
        img = viewed.get(name) or _embedded(target)
        # Only explicit assistant links in the originating workspace's outputs may read files.
        if not img and cwd and not name.startswith("//") and "\\" not in name:
            try:
                path = (cwd / name).resolve()
                if (path.is_relative_to(cwd / "outputs") and path.suffix.lower() in
                        {".jpg", ".jpeg", ".png", ".gif", ".webp"} and path.is_file()):
                    img = _image(path.read_bytes())
            except (OSError, ValueError):
                pass
        if img:
            pics.append(img)
            return f"![{label}](./{img.rel_path})"
        return f"[{label or '图片'} · 本地图片不可用]"

    return _LOCAL_IMAGE.sub(replace, text)


def load_codex_session(target: str, *, since_clear: bool = False) -> SessionDocument:
    sid, path = _resolve(target)
    cwd = None
    items: list[ChatItem] = []
    viewed: dict[str, AssetRef] = {}
    pending_views: list[str] = []
    previous: ChatItem | None = None
    calls: dict[str, ChatItem] = {}
    turn = ""
    completed = set()
    started = {}
    durations = {}
    for n, row in _rows(path):
        kind = row.get("type")
        p = row.get("payload") or {}
        ts = _time(row.get("timestamp"))
        typ = p.get("type")
        if kind == "session_meta":
            if p.get("id") and p["id"].lower() != sid:
                raise ValueError("Codex rollout ID differs from the requested thread.")
            if p.get("cwd") and Path(p["cwd"]).is_absolute():
                cwd = Path(p["cwd"]).resolve()
        if kind == "event_msg" and typ == "task_started":
            turn = p.get("turn_id") or str(n)
            started[turn] = ts
            previous = None
            viewed.clear()
            pending_views.clear()
            calls.clear()
        if kind == "event_msg" and typ == "task_complete":
            completed.add(turn)
            durations[turn] = p.get("duration_ms") or ts - started.get(turn, ts)
        if kind == "event_msg" and typ in ("thread_rolled_back", "thread_rollback"):
            count = int(p.get("num_turns") or 0)
            users = [i for i, it in enumerate(items) if it.role == "user"]
            if count > 0 and users:
                del items[users[-min(count, len(users))]:]
            previous = None
            viewed.clear()
            pending_views.clear()
            calls.clear()
            continue
        item_id = f"line-{n}"
        if msg := _message(row):
            role, text, urls, stream = msg
            pics = [img for url in urls if (img := _embedded(url))]
            # Match only adjacent mirrors of the same public message. Some sessions change
            # record format mid-thread, and a user turn must never disappear across that boundary.
            if (previous and previous.role == role and previous.meta.get("original") == text
                    and stream not in previous.meta["streams"]):
                previous.meta["streams"].append(stream)
                if pics and not previous.images:
                    previous.images = pics
                    previous.text = text
                continue
            if role == "user":
                viewed.clear()
                pending_views.clear()
            meta = {"original": text, "streams": [stream]}
            if role == "assistant":
                before = len(pics)
                text = _link_images(text, cwd, viewed, pics)
                meta["inline"] = len(pics) - before
            if not text and not pics and role == "user":
                text = "[图片附件不可用]"
            if text or pics:
                previous = ChatItem(item_id, "message", role, text, ts, n, turn, images=pics, meta=meta)
                items.append(previous)
            continue
        if kind == "event_msg" and typ == "context_cleared":
            previous = None
            viewed.clear()
            pending_views.clear()
            calls.clear()
            if since_clear:
                items.clear()
            else:
                items.append(ChatItem(item_id, "context-clear", observed_at=ts, sequence=n))
            continue
        # Use typed UI activity and embedded output images. Never serialize arguments, logs or model internals.
        label = ""
        pics = []
        status = ""
        call_id = p.get("call_id")
        if kind == "response_item" and typ in ("function_call", "custom_tool_call", "web_search_call"):
            # The desktop "exec" wrapper emits its own CommandExecution and Extension items.
            label = "网页检索" if typ == "web_search_call" else {
                "exec_command": "执行命令", "shell": "执行命令", "shell_command": "执行命令",
                "apply_patch": "修改文件", "web_search": "网页检索", "web.run": "网页检索",
            }.get(p.get("name"), "")
        elif kind == "event_msg" and typ == "exec_command_end":
            label = "执行命令"
            status = "完成" if p.get("exit_code") == 0 else "失败"
        elif kind == "event_msg" and typ == "item_completed":
            info = p.get("item") or {}
            action = info.get("type")
            call_id = info.get("id")
            if action == "ImageView":
                pending_views.append(_norm(str(info.get("path", ""))))
            elif action == "Extension" and info.get("kind") == "web.search":
                label = "网页检索"
            elif action in ("CommandExecution", "FileChange", "McpToolCall", "WebSearch"):
                label = {"CommandExecution": "执行命令", "FileChange": "修改文件",
                         "McpToolCall": "调用工具", "WebSearch": "网页检索"}[action]
                status = {"completed": "完成", "failed": "失败", "declined": "未执行"}.get(info.get("status"), "")
        elif kind == "response_item" and typ in ("custom_tool_call_output", "function_call_output"):
            output = p.get("output")
            if isinstance(output, list):
                pics = [img for part in output if isinstance(part, dict) and part.get("type") in ("input_image", "image")
                        and (img := _embedded(part.get("image_url") or part.get("url")))]
                if pics and len(pending_views) == len(pics):
                    viewed.update(zip(pending_views, pics))
                if pics:
                    label = "查看图像"
                pending_views.clear()
        elif kind == "response_item" and typ == "image_generation_call" and p.get("result"):
            if img := _embedded("data:image/png;base64," + p["result"]):
                items.append(ChatItem(item_id, "message", "assistant", "", ts, n, turn, images=[img]))
        if label:
            if call_id and call_id in calls and calls[call_id].meta["name"] == label and not pics:
                if status:
                    calls[call_id].meta["status"] = status
                continue
            activity = ChatItem(item_id, "tool-call", observed_at=ts, sequence=n, turn_id=turn,
                                images=pics, meta={"name": label, "status": status})
            items.append(activity)
            if call_id:
                calls[call_id] = activity

    public = []
    for it in items:
        it.meta.pop("original", None)
        it.meta.pop("streams", None)
        if it.role == "user" and it.turn_id in durations:
            it.meta["duration_ms"] = durations[it.turn_id]
        if it.turn_id in started:
            it.is_completed_turn = it.turn_id in completed
        if not public and it.role != "user":
            continue
        public.append(it)
    if not public:
        raise ValueError("No public user messages found in this Codex thread.")
    assets = {img.asset_id: img for it in public for img in it.images}
    return SessionDocument(sid, "openai", public[0].text[:100] or "Codex", "codex-rollout",
                           public[0].observed_at, public[-1].observed_at, host="codex", app="Codex",
                           items=public, assets=list(assets.values()))
