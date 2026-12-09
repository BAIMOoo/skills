"""Read T3 Code threads in read-only mode.

T3 Code keeps thread projections in `<T3CODE_HOME or ~/.t3>/userdata/statev2.sqlite`
on both Windows and macOS. The schema is internal to T3 Code, so every entry point
checks the tables and columns it reads and stops with a clear error when they change.
"""

from __future__ import annotations

import glob
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from models import AssetRef, ChatItem, SessionDocument, SessionSummary
from orca_reader import (
    _AssetRegistry,
    _connect_readonly,
    _extract_inline_images_and_visuals,
    _parse_iso_ms,
)

DB_RELATIVE_PATH = Path("userdata") / "statev2.sqlite"
THREADS = "orchestration_v2_projection_threads"
MESSAGES = "orchestration_v2_projection_messages"
TURN_ITEMS = "orchestration_v2_projection_turn_items"
RUNS = "orchestration_v2_projection_runs"
_REQUIRED_COLUMNS = {
    THREADS: {"thread_id", "title", "created_at", "updated_at", "deleted_at", "provider_instance_id"},
    MESSAGES: {"message_id", "thread_id", "role", "created_at", "payload_json"},
}
_ACTIVITY_COLUMNS = {"turn_item_id", "thread_id", "ordinal", "type", "payload_json"}
_RUN_COLUMNS = {"run_id", "thread_id", "status", "ordinal"}
_ACTIVE_RUN_STATUSES = {"running", "pending", "queued", "starting"}
_PROVIDER_NAMES = {"claudeagent": "claude", "claude": "claude"}
_TOOL_OUTPUT_CHARS = 12000
_MIN_FRAGMENT = 8


def resolve_t3_home(explicit: str | Path | None = None) -> Path:
    """T3 Code data directory: --t3-home, then $T3CODE_HOME, then ~/.t3."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_home = os.environ.get("T3CODE_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return Path.home() / ".t3"


def t3_db_path(home: str | Path | None = None) -> Path:
    return resolve_t3_home(home) / DB_RELATIVE_PATH


def current_thread_id() -> str:
    """Thread the calling agent runs in; T3 Code exports it to every agent shell."""
    thread_id = os.environ.get("T3CODE_THREAD_ID", "").strip()
    if not thread_id:
        raise RuntimeError(
            "T3CODE_THREAD_ID is not set, so the current T3 Code thread is unknown. "
            "Pass --session <thread_id> explicitly or run `list --host t3`."
        )
    return thread_id


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.DatabaseError:
        return set()


def _check_schema(conn: sqlite3.Connection, db_path: Path) -> None:
    for table, needed in _REQUIRED_COLUMNS.items():
        missing = needed - _columns(conn, table)
        if missing:
            raise RuntimeError(
                f"Unrecognized T3 Code database schema in {db_path} "
                f"({table} lacks {sorted(missing)}); T3 Code may have been upgraded."
            )


def _json(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _provider_name(instance_id: Any) -> str:
    raw = str(instance_id or "").strip()
    return _PROVIDER_NAMES.get(raw.lower(), raw.lower() or "t3")


def require_db(home: str | Path | None = None) -> Path:
    """Path of the T3 Code database; a missing one names where it was looked for."""
    db_path = t3_db_path(home)
    if not db_path.is_file():
        raise FileNotFoundError(f"T3 Code database not found: {db_path}. Pass --t3-home or set T3CODE_HOME.")
    return db_path


def _open(home: str | Path | None) -> tuple[sqlite3.Connection, Path]:
    db_path = require_db(home)
    conn = _connect_readonly(db_path)
    try:
        _check_schema(conn, db_path)
    except Exception:
        conn.close()
        raise
    return conn, db_path


def _resolve_thread_id(conn: sqlite3.Connection, target: str) -> str | None:
    row = conn.execute(f"SELECT thread_id FROM {THREADS} WHERE thread_id=? AND deleted_at IS NULL", (target,)).fetchone()
    if row:
        return str(row[0])
    escaped = target.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like_sql = f"SELECT thread_id FROM {THREADS} WHERE thread_id LIKE ? ESCAPE '\\' AND deleted_at IS NULL LIMIT 5"
    rows = conn.execute(like_sql, (escaped + "%",)).fetchall()
    if not rows and len(target) >= _MIN_FRAGMENT:
        # Delegate threads have long IDs; `list` shows the last UUID's first characters.
        rows = conn.execute(like_sql, ("%" + escaped + "%",)).fetchall()
    if len(rows) == 1:
        return str(rows[0][0])
    if len(rows) > 1:
        raise ValueError(f"Ambiguous T3 Code thread ID '{target}': matches {', '.join(r[0] for r in rows)}")
    return None


def has_thread(target: str, home: str | Path | None = None) -> bool:
    """True when `target` names a T3 Code thread (exact ID or unique prefix)."""
    if not target or target == "current" or not t3_db_path(home).is_file():
        return False
    try:
        conn, _ = _open(home)
    except (OSError, RuntimeError, sqlite3.DatabaseError):
        return False
    try:
        return _resolve_thread_id(conn, target.strip()) is not None
    except ValueError:
        return True
    finally:
        conn.close()


def list_t3_threads(
    home: str | Path | None = None,
    *,
    limit: int = 20,
    query: str | None = None,
) -> list[SessionSummary]:
    """Recent T3 Code threads, newest first; empty when T3 Code is not installed."""
    if not t3_db_path(home).is_file():
        return []
    conn, _ = _open(home)
    q_low = query.strip().lower() if query and query.strip() else None
    results: list[SessionSummary] = []
    try:
        rows = conn.execute(
            f"""
            SELECT t.thread_id, t.title, t.created_at, t.updated_at, t.provider_instance_id,
                   (SELECT COUNT(*) FROM {MESSAGES} m WHERE m.thread_id = t.thread_id) AS message_count
            FROM {THREADS} t
            WHERE t.deleted_at IS NULL
            ORDER BY t.updated_at DESC
            """
        )
        for thread_id, title, created_at, updated_at, provider, message_count in rows:
            title_str = str(title or "").strip() or "(Untitled thread)"
            if q_low and q_low not in title_str.lower() and q_low not in str(thread_id).lower():
                continue
            results.append(
                SessionSummary(
                    session_id=str(thread_id),
                    provider=_provider_name(provider),
                    title=title_str,
                    source="t3-statev2",
                    created_at=_parse_iso_ms(created_at),
                    updated_at=_parse_iso_ms(updated_at),
                    message_count=int(message_count or 0),
                    host="t3",
                )
            )
            if len(results) >= limit:
                break
    finally:
        conn.close()
    return results


def _is_injected_user_message(payload: dict[str, Any]) -> bool:
    """Notices T3 Code posts as user messages (delegate results, resume prompts,
    the /compact it sends when someone returns to an idle thread)."""
    if "delegatedCompletion" in payload or "idleCompaction" in payload:
        return True
    created_by = str(payload.get("createdBy") or "")
    source = str(payload.get("creationSource") or "")
    return created_by == "agent" and source in ("server", "provider")


def _attachment_image(att: Any, attachments_dir: Path, registry: _AssetRegistry) -> AssetRef | None:
    if not isinstance(att, dict):
        return None
    mime = str(att.get("mimeType") or "")
    if str(att.get("type") or "") != "image" and not mime.startswith("image/"):
        return None
    att_id = str(att.get("id") or "").strip()
    if not att_id or "/" in att_id or "\\" in att_id or ".." in att_id:
        return None
    root = attachments_dir.resolve()
    # T3 Code saves an attachment as `<id>.<ext>`; that name wins over others that
    # merely start with the ID, and files that are not images are passed over.
    candidates = sorted(attachments_dir.glob(glob.escape(att_id) + "*"), key=lambda p: (p.stem != att_id, p.name))
    for candidate in candidates:
        path = candidate.resolve()
        if path.parent != root or not path.is_file():
            continue
        ref = registry.register_image(str(path), str(att.get("name") or ""))
        if ref is not None:
            return ref
    return None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def _search_results_text(results: Any) -> str:
    if isinstance(results, str):
        return results
    if isinstance(results, list):
        lines = []
        for entry in results:
            if isinstance(entry, dict):
                parts = [str(entry.get(k)) for k in ("title", "url") if entry.get(k)]
                lines.append(" — ".join(parts) or json.dumps(entry, ensure_ascii=False))
            else:
                lines.append(str(entry))
        return "\n".join(lines)
    return "" if results is None else json.dumps(results, ensure_ascii=False)


def _question_meta(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Map T3 user_input_request into the question shape the renderer draws."""
    answers = (payload.get("questionAnswer") or {}).get("answers") or {}
    questions, resolution = [], []
    for n, q in enumerate(payload.get("questions") or [], 1):
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or f"q{n}")
        options = [
            {"id": str(o.get("value") or o.get("label") or ""), "label": str(o.get("label") or o.get("value") or "")}
            for o in q.get("options") or []
            if isinstance(o, dict)
        ]
        questions.append({"id": qid, "question": str(q.get("question") or q.get("header") or ""), "options": options})
        chosen = answers.get(qid)
        picked = [str(c) for c in chosen] if isinstance(chosen, list) else ([str(chosen)] if chosen else [])
        if answers.get(f"{qid}_other"):
            picked.append(str(answers[f"{qid}_other"]))
        resolution.append({"questionId": qid, "optionIds": picked})
    if not questions:
        return None
    return {"questions": questions, "resolution": {"answers": resolution}}


def _activity_item(item_id: str, kind: str, payload: dict[str, Any]) -> ChatItem | None:
    """Reasoning, tool calls, and answered questions from T3 turn items."""
    observed_at = _parse_iso_ms(payload.get("startedAt") or payload.get("completedAt"))
    run_id = str(payload.get("runId") or "")

    def tool(name: str, tool_input: Any, output: Any = "", exit_code: Any = None) -> ChatItem:
        meta: dict[str, Any] = {"name": name, "input": tool_input}
        if exit_code is not None:
            meta["exitCode"] = exit_code
        text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
        return ChatItem(
            item_id=item_id,
            kind="tool-call",
            text=_clip(text or "", _TOOL_OUTPUT_CHARS),
            observed_at=observed_at,
            turn_id=run_id,
            meta=meta,
        )

    if kind == "reasoning":
        text = str(payload.get("text") or "").strip()
        return ChatItem(item_id=item_id, kind="message", role="reasoning", text=text, observed_at=observed_at, turn_id=run_id) if text else None
    if kind == "command_execution":
        return tool("shell", {"command": str(payload.get("input") or "")}, payload.get("output") or "", payload.get("exitCode"))
    if kind == "dynamic_tool":
        return tool(str(payload.get("toolName") or payload.get("title") or "tool"), payload.get("input"))
    if kind == "web_search":
        patterns = payload.get("patterns")
        query = " | ".join(str(p) for p in patterns) if isinstance(patterns, list) else str(patterns or "")
        return tool("web_search", {"query": query}, _search_results_text(payload.get("results")))
    if kind == "file_search":
        return tool("file_search", {"query": str(payload.get("pattern") or "")})
    if kind == "file_change":
        return tool("file_change", {"path": str(payload.get("fileName") or payload.get("title") or "")})
    if kind == "subagent":
        return tool("subagent", {"prompt": _clip(str(payload.get("prompt") or ""), 400)}, payload.get("result") or "")
    if kind == "user_input_request":
        meta = _question_meta(payload)
        if meta:
            return ChatItem(item_id=item_id, kind="question", observed_at=observed_at, turn_id=run_id, meta=meta)
    return None


def _by_run(timeline: list[tuple[int, int, ChatItem]], run_ordinal: dict[str, int]) -> list[tuple[int, int, ChatItem]]:
    """Put runs in the order they ran, keeping time order within each run.

    An item without a run joins the run under way at its time. A queued message
    does not mark that: it was typed while an earlier run was still answering,
    so its time says nothing about when its own run began.
    """

    def is_question(item: ChatItem) -> bool:
        return item.kind == "message" and item.role == "user"

    answered_until: dict[int, int] = {}
    for at, _, item in timeline:
        run = run_ordinal.get(item.turn_id)
        if run is not None and not is_question(item):
            answered_until[run] = max(at, answered_until.get(run, at))

    current = min(run_ordinal.values())
    keyed = []
    for at, order, item in timeline:
        run = run_ordinal.get(item.turn_id)
        if run is None:
            run = current
        elif not (is_question(item) and any(end > at for r, end in answered_until.items() if r < run)):
            current = run
        keyed.append((run, at, order, item))
    keyed.sort(key=lambda row: row[:3])
    return [(at, order, item) for _, at, order, item in keyed]


def load_t3_session(session_target: str, home: str | Path | None = None) -> SessionDocument:
    """Load a T3 Code thread by 'current', exact ID, or unique ID prefix."""
    target = current_thread_id() if session_target == "current" else session_target.strip()
    if not target:
        raise ValueError("Session target cannot be empty.")
    conn, db_path = _open(home)
    try:
        thread_id = _resolve_thread_id(conn, target)
        if not thread_id:
            raise KeyError(f"T3 Code thread '{target}' not found in {db_path}")
        title, created_at, updated_at, provider = conn.execute(
            f"SELECT title, created_at, updated_at, provider_instance_id FROM {THREADS} WHERE thread_id=?",
            (thread_id,),
        ).fetchone()
        userdata_dir = db_path.parent
        registry = _AssetRegistry(userdata_dir, thread_id)
        attachments_dir = userdata_dir / "attachments"

        # A reply is finished only once its run is; the in-progress run is the
        # request that triggered this export. Runs are numbered in the order
        # they ran, which is the conversation order: a queued message keeps
        # the time it was typed, not the time it was answered.
        run_status: dict[str, str] = {}
        run_ordinal: dict[str, int] = {}
        if _RUN_COLUMNS <= _columns(conn, RUNS):
            for run_id, status, ordinal in conn.execute(
                f"SELECT run_id, status, ordinal FROM {RUNS} WHERE thread_id=?", (thread_id,)
            ):
                run_status[str(run_id)] = str(status or "")
                if isinstance(ordinal, int):
                    run_ordinal[str(run_id)] = ordinal

        timeline: list[tuple[int, int, ChatItem]] = []
        asked_at: dict[str, int] = {}
        rows = conn.execute(
            f"SELECT message_id, role, created_at, payload_json FROM {MESSAGES} "
            "WHERE thread_id=? ORDER BY created_at ASC, message_id ASC",
            (thread_id,),
        )
        for message_id, role, msg_created_at, payload_json in rows:
            if role not in ("user", "assistant"):
                continue
            payload = _json(payload_json)
            if role == "user" and _is_injected_user_message(payload):
                continue
            text, images, visuals = _extract_inline_images_and_visuals(str(payload.get("text") or ""), registry)
            if role == "user":
                for att in payload.get("attachments") or []:
                    ref = _attachment_image(att, attachments_dir, registry)
                    if ref is not None and ref not in images:
                        images.append(ref)
            observed_at = _parse_iso_ms(msg_created_at)
            run_id = str(payload.get("runId") or "")
            item = ChatItem(
                item_id=str(message_id),
                kind="message",
                role=str(role),
                text=text,
                observed_at=observed_at,
                turn_id=run_id,
                is_completed_turn=not payload.get("streaming")
                and run_status.get(run_id, "") not in _ACTIVE_RUN_STATUSES,
                images=images,
                visuals=visuals,
            )
            if role == "user" and run_id:
                asked_at.setdefault(run_id, observed_at)
            timeline.append((observed_at, len(timeline), item))

        if _ACTIVITY_COLUMNS <= _columns(conn, TURN_ITEMS):
            activity_rows = conn.execute(
                f"SELECT turn_item_id, type, payload_json FROM {TURN_ITEMS} WHERE thread_id=? ORDER BY ordinal ASC",
                (thread_id,),
            )
            previous_at = 0
            for turn_item_id, kind, payload_json in activity_rows:
                item = _activity_item(str(turn_item_id), str(kind), _json(payload_json))
                if item is None:
                    continue
                # A row without a timestamp keeps its place: after the row before it
                # and after the message that started its run.
                at = item.observed_at or max(previous_at, asked_at.get(item.turn_id, 0))
                previous_at = at
                timeline.append((at, len(timeline), item))
    finally:
        conn.close()

    timeline.sort(key=lambda row: (row[0], row[1]))
    if run_ordinal:
        timeline = _by_run(timeline, run_ordinal)
    doc = SessionDocument(
        session_id=thread_id,
        provider=_provider_name(provider),
        title=str(title or "").strip(),
        source="t3-statev2",
        created_at=_parse_iso_ms(created_at),
        updated_at=_parse_iso_ms(updated_at),
        host="t3",
        app="T3 Code",
    )
    for seq, (_, _, item) in enumerate(timeline, 1):
        item.sequence = seq
        doc.items.append(item)
    doc.assets = registry.assets
    doc.visuals = registry.visuals
    return doc
