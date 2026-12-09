"""Read Orca chat and CLI sessions in read-only mode."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from models import AssetRef, ChatItem, SessionDocument, SessionSummary, VisualRef

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"}
VISUAL_LINE_RE = re.compile(r'^::orca-visual\{([^}]*)\}\s*$')
VISUAL_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)="([^"]*)"')
MD_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)')
FENCE_RE = re.compile(r'^\s*(`{3,}|~{3,})')

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except Exception:
    _stdlib_zstd = None


def resolve_orca_user_data_dir(explicit: str | Path | None = None) -> Path:
    """Resolve Orca userData directory across Windows, macOS, and Linux."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("ORCA_USER_DATA_PATH", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "orca"
        return Path.home() / "AppData" / "Roaming" / "orca"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "orca"
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "orca"


def resolve_current_session_id(timeout_s: float = 10.0) -> str:
    """Resolve the active Orca conversation session ID via `orca status --json`."""
    cli = os.environ.get("ORCA_CLI_COMMAND", "").strip() or "orca"
    try:
        proc = subprocess.run(
            [shutil.which(cli) or cli, "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except OSError as exc:
        raise RuntimeError(
            f"Unable to invoke `{cli} status --json`: {exc}. "
            "Pass --session <session_id> explicitly instead."
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"`{cli} status --json` exited with {proc.returncode}: {detail}. "
            "Pass --session <session_id> explicitly instead."
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Failed to parse `{cli} status --json` output: {exc}") from exc

    caller = (payload.get("result") or {}).get("caller") or {}
    raw_id = str(caller.get("orcaSessionId") or "").strip()
    if not raw_id:
        raise RuntimeError(
            "Current Orca session ID was not returned by `orca status --json`. "
            "Pass --session <session_id> explicitly or run `list` to pick one."
        )
    if raw_id.startswith("orca_session_id:"):
        raw_id = raw_id[len("orca_session_id:") :]
    return raw_id


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _parse_iso_ms(ts: Any) -> int:
    if isinstance(ts, (int, float)):
        return int(ts)
    if not isinstance(ts, str) or not ts.strip():
        return 0
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


def _decode_blob(blob: bytes | None) -> Any:
    if not blob:
        return None
    tag = blob[0]
    raw: bytes | None = None
    if tag == 0:
        raw = blob[1:]
    elif tag == 1 and _stdlib_zstd is not None:
        try:
            raw = _stdlib_zstd.decompress(blob[1:])
        except Exception:
            raw = None
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return raw.decode("utf-8", errors="replace")


def _safe_filename(name: str, fallback: str = "file") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip(".-")
    return cleaned[:96] if cleaned else fallback


def _resolve_local_file_path(raw_target: str) -> Path | None:
    if not raw_target:
        return None
    target = raw_target.strip()
    if target.startswith(("http://", "https://", "data:", "blob:")):
        return None
    if target.startswith("file://"):
        parsed = urlparse(target)
        path_part = unquote(parsed.path)
        if sys.platform == "win32" and re.match(r"^/[A-Za-z]:", path_part):
            path_part = path_part[1:]
        candidate = Path(path_part)
    else:
        candidate = Path(target)
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    return resolved if resolved.is_file() else None


class _AssetRegistry:
    """Deduplicate images and inline HTML visuals across turns."""

    def __init__(self, user_data_dir: Path, session_id: str) -> None:
        self.user_data_dir = user_data_dir
        self.session_id = session_id
        self.scratch_dir = (
            user_data_dir
            / "chat-scratch"
            / hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32]
        )
        self._assets_by_key: dict[str, AssetRef] = {}
        self._visuals_by_key: dict[str, VisualRef] = {}

    @property
    def assets(self) -> list[AssetRef]:
        return list(self._assets_by_key.values())

    @property
    def visuals(self) -> list[VisualRef]:
        return list(self._visuals_by_key.values())

    def register_image(self, raw_path: str, alt: str = "") -> AssetRef | None:
        resolved = _resolve_local_file_path(raw_path)
        if resolved is None:
            return None
        ext = resolved.suffix.lower()
        if ext not in IMAGE_EXTENSIONS:
            return None
        key = str(resolved).lower() if sys.platform == "win32" else str(resolved)
        if key in self._assets_by_key:
            existing = self._assets_by_key[key]
            if alt and not existing.alt:
                existing.alt = alt
            return existing

        try:
            data = resolved.read_bytes()
        except OSError:
            return None
        digest = hashlib.sha256(data).hexdigest()[:10]
        stem = _safe_filename(resolved.stem, "image")
        rel_path = f"assets/{digest}-{stem}{ext}"
        mime, _ = mimetypes.guess_type(resolved.name)
        ref = AssetRef(
            asset_id=f"img-{len(self._assets_by_key) + 1}",
            source_path=str(resolved),
            rel_path=rel_path,
            alt=alt.strip(),
            media_type=mime or "image/png",
            byte_size=len(data),
            exists=True,
        )
        self._assets_by_key[key] = ref
        return ref

    def register_visual(self, bare_file: str, title: str = "") -> VisualRef | None:
        name = bare_file.strip()
        if (
            not name
            or "/" in name
            or "\\" in name
            or ".." in name
            or not name.lower().endswith((".html", ".htm"))
        ):
            return None
        candidate = (self.scratch_dir / name).resolve()
        try:
            candidate.relative_to(self.scratch_dir.resolve())
        except ValueError:
            return None
        if not candidate.is_file():
            return None

        key = str(candidate).lower() if sys.platform == "win32" else str(candidate)
        if key in self._visuals_by_key:
            return self._visuals_by_key[key]

        safe_name = _safe_filename(candidate.stem, f"visual-{len(self._visuals_by_key) + 1}") + ".html"
        ref = VisualRef(
            visual_id=f"vis-{len(self._visuals_by_key) + 1}",
            source_path=str(candidate),
            rel_path=f"visuals/{safe_name}",
            original_file=name,
            title=title.strip() or candidate.stem,
            byte_size=candidate.stat().st_size,
            exists=True,
        )
        self._visuals_by_key[key] = ref
        return ref


def _extract_inline_images_and_visuals(
    text: str,
    registry: _AssetRegistry,
) -> tuple[str, list[AssetRef], list[VisualRef]]:
    """Rewrite local markdown images and ::orca-visual directives outside code fences."""
    if not text:
        return "", [], []

    found_images: list[AssetRef] = []
    found_visuals: list[VisualRef] = []
    out_lines: list[str] = []
    fence_char = ""
    fence_len = 0

    for line in text.splitlines(keepends=True):
        stripped_nl = line.rstrip("\r\n")
        nl = line[len(stripped_nl) :]
        fence_match = FENCE_RE.match(stripped_nl)
        if fence_match:
            marker = fence_match.group(1)
            if not fence_char:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and stripped_nl.strip() == marker:
                fence_char = ""
                fence_len = 0
            out_lines.append(line)
            continue

        if fence_char:
            out_lines.append(line)
            continue

        vis_match = VISUAL_LINE_RE.match(stripped_nl.strip())
        if vis_match:
            attrs = dict(VISUAL_ATTR_RE.findall(vis_match.group(1)))
            bare_file = attrs.get("file", "")
            title = attrs.get("title", "")
            vis = registry.register_visual(bare_file, title)
            if vis is not None:
                found_visuals.append(vis)
                out_lines.append(f"[[orca-visual:{vis.visual_id}]]{nl}")
                continue

        def _rewrite_md_img(match: re.Match[str]) -> str:
            alt, target = match.group(1), match.group(2)
            asset = registry.register_image(target, alt)
            if asset is None:
                return match.group(0)
            found_images.append(asset)
            return f"![{alt}](./{asset.rel_path})"

        rewritten = MD_IMAGE_RE.sub(_rewrite_md_img, stripped_nl)
        out_lines.append(rewritten + nl)

    return "".join(out_lines), found_images, found_visuals


def list_sessions(
    user_data_dir: str | Path | None = None,
    *,
    limit: int = 20,
    query: str | None = None,
    include_cli_fallback: bool = True,
) -> list[SessionSummary]:
    """List recent Orca sessions ordered by most recent activity."""
    root = resolve_orca_user_data_dir(user_data_dir)
    domain_db = root / "agent-session-domain.db"
    results: list[SessionSummary] = []
    seen_ids: set[str] = set()
    q_low = query.strip().lower() if query and query.strip() else None

    if domain_db.is_file():
        conn = _connect_readonly(domain_db)
        try:
            sql = """
                SELECT
                    r.session_id,
                    json_extract(r.record_json, '$.provider') AS provider,
                    json_extract(r.record_json, '$.conversationName') AS title,
                    COALESCE(json_extract(r.record_json, '$.createdAt'), 0) AS created_at,
                    COALESCE(j.last_activity_at, json_extract(r.record_json, '$.updatedAt'), 0) AS updated_at,
                    COALESCE(j.workspace_id, '') AS workspace_id,
                    COALESCE(j.epoch, '') AS epoch
                FROM agent_session_records r
                LEFT JOIN journal_chat_state j ON r.session_id = j.session_id
                ORDER BY updated_at DESC
            """
            for sid, provider, title, created_at, updated_at, workspace_id, epoch in conn.execute(sql):
                title_str = str(title or "").strip() or "(Untitled session)"
                if q_low and q_low not in title_str.lower() and q_low not in sid.lower():
                    continue
                msg_count = 0
                if epoch:
                    row = conn.execute(
                        """
                        SELECT COUNT(*) FROM journal_items
                        WHERE session_id=? AND epoch=? AND hidden=0
                          AND kind='message' AND message_role IN ('user', 'assistant')
                        """,
                        (sid, epoch),
                    ).fetchone()
                    msg_count = int(row[0]) if row else 0
                seen_ids.add(sid)
                results.append(
                    SessionSummary(
                        session_id=sid,
                        provider=str(provider or "unknown"),
                        title=title_str,
                        source="domain-db",
                        created_at=int(created_at or 0),
                        updated_at=int(updated_at or 0),
                        message_count=msg_count,
                        workspace_id=str(workspace_id or ""),
                    )
                )
                if len(results) >= limit:
                    break
        finally:
            conn.close()

    if include_cli_fallback and len(results) < limit:
        search_db = root / "ai-vault" / "session-search.sqlite"
        if search_db.is_file():
            conn = _connect_readonly(search_db)
            try:
                sql = """
                    SELECT session_id, agent, title, created_at, updated_at, message_count, branch
                    FROM sessions
                    ORDER BY updated_at DESC
                """
                for sid, agent, title, created_at, updated_at, msg_count, branch in conn.execute(sql):
                    if sid in seen_ids:
                        continue
                    title_str = str(title or "").strip() or "(Untitled session)"
                    if q_low and q_low not in title_str.lower() and q_low not in sid.lower():
                        continue
                    seen_ids.add(sid)
                    results.append(
                        SessionSummary(
                            session_id=sid,
                            provider=str(agent or "unknown"),
                            title=title_str,
                            source="session-search",
                            created_at=_parse_iso_ms(created_at),
                            updated_at=_parse_iso_ms(updated_at),
                            message_count=int(msg_count or 0),
                            branch=str(branch or ""),
                        )
                    )
                    if len(results) >= limit:
                        break
            finally:
                conn.close()

    results.sort(key=lambda item: item.updated_at, reverse=True)
    return results[:limit]


def _resolve_domain_session_id(conn: sqlite3.Connection, target: str) -> str | None:
    row = conn.execute(
        "SELECT session_id FROM agent_session_records WHERE session_id=?",
        (target,),
    ).fetchone()
    if row:
        return str(row[0])
    rows = conn.execute(
        "SELECT session_id FROM agent_session_records WHERE session_id LIKE ? LIMIT 5",
        (target + "%",),
    ).fetchall()
    if len(rows) == 1:
        return str(rows[0][0])
    if len(rows) > 1:
        candidates = ", ".join(r[0] for r in rows)
        raise ValueError(f"Ambiguous session prefix '{target}': matches {candidates}")
    return None


def _extract_tool_output(body: dict[str, Any], detail_json: str | None, output_blob: bytes | None) -> str:
    decoded = _decode_blob(output_blob)
    if isinstance(decoded, str) and decoded.strip():
        return decoded
    if isinstance(decoded, dict):
        for k in ("text", "output", "stdout", "head"):
            if isinstance(decoded.get(k), str) and decoded[k]:
                return decoded[k]
    if detail_json:
        try:
            dj = json.loads(detail_json)
            if isinstance(dj, dict):
                for k in ("output", "text", "stdout"):
                    if isinstance(dj.get(k), str) and dj[k]:
                        return dj[k]
        except Exception:
            pass
    out = body.get("output")
    if isinstance(out, dict):
        return str(out.get("head") or "")
    if isinstance(out, str):
        return out
    return ""


def _extract_diff_patch(body: dict[str, Any], detail_json: str | None, output_blob: bytes | None) -> str:
    decoded = _decode_blob(output_blob)
    if isinstance(decoded, str) and decoded.strip():
        return decoded
    if isinstance(decoded, dict) and isinstance(decoded.get("patch"), str):
        return decoded["patch"]
    if detail_json:
        try:
            dj = json.loads(detail_json)
            if isinstance(dj, dict) and isinstance(dj.get("patch"), str):
                return dj["patch"]
        except Exception:
            pass
    patch = body.get("patch")
    if isinstance(patch, dict):
        return str(patch.get("head") or "")
    if isinstance(patch, str):
        return patch
    return ""


def _load_from_domain_db(
    conn: sqlite3.Connection,
    session_id: str,
    user_data_dir: Path,
    *,
    since_clear: bool,
) -> SessionDocument:
    rec_raw = conn.execute(
        "SELECT record_json FROM agent_session_records WHERE session_id=?",
        (session_id,),
    ).fetchone()
    if not rec_raw:
        raise KeyError(f"Session '{session_id}' not found in agent-session-domain.db")
    record = json.loads(rec_raw[0])
    state_row = conn.execute(
        "SELECT workspace_id, epoch, last_activity_at FROM journal_chat_state WHERE session_id=?",
        (session_id,),
    ).fetchone()
    workspace_id = str(state_row[0]) if state_row and state_row[0] else ""
    epoch = str(state_row[1]) if state_row and state_row[1] else ""
    last_activity = int(state_row[2]) if state_row and state_row[2] else 0

    provider = str(record.get("provider") or "unknown")
    title = str(record.get("conversationName") or "").strip() or f"Orca Session {session_id[:8]}"
    created_at = int(record.get("createdAt") or 0)
    updated_at = max(last_activity, int(record.get("updatedAt") or 0))

    doc = SessionDocument(
        session_id=session_id,
        provider=provider,
        title=title,
        source="domain-db",
        created_at=created_at,
        updated_at=updated_at,
        workspace_id=workspace_id,
    )
    if not epoch:
        return doc

    tombstones = {
        r[0]
        for r in conn.execute(
            "SELECT item_id FROM journal_item_tombstones WHERE session_id=? AND epoch=?",
            (session_id, epoch),
        )
    }
    removed_turns = {
        r[0]
        for r in conn.execute(
            "SELECT turn_id FROM journal_removed_turns WHERE session_id=? AND epoch=?",
            (session_id, epoch),
        )
    }

    rows = conn.execute(
        """
        SELECT item_id, kind, message_role, turn_id, turn_item_id, sequence,
               context_clear, payload_json, detail_json, output_blob
        FROM journal_items
        WHERE session_id=? AND epoch=? AND hidden=0 AND subagent_row=0
        ORDER BY sequence ASC, sequence_index ASC, ordinal ASC
        """,
        (session_id, epoch),
    ).fetchall()

    # Determine completion state of turns
    turn_completed: dict[str, bool] = {}
    clear_floor = 0
    for item_id, kind, _, turn_id, turn_item_id, seq, ctx_clear, pj, _, _ in rows:
        if item_id in tombstones or (turn_id and turn_id in removed_turns):
            continue
        if since_clear and ctx_clear:
            clear_floor = max(clear_floor, int(seq or 0))
        if kind == "turn":
            body = json.loads(pj).get("body", {})
            state = body.get("state")
            turn_completed[item_id] = state in ("completed", "done", "ended", None)

    registry = _AssetRegistry(user_data_dir, session_id)

    for item_id, kind, role, turn_id, turn_item_id, seq, ctx_clear, pj, dj, ob in rows:
        if item_id in tombstones or (turn_id and turn_id in removed_turns):
            continue
        seq_i = int(seq or 0)
        if since_clear and seq_i <= clear_floor:
            continue

        payload = json.loads(pj)
        body = payload.get("body") if isinstance(payload, dict) else {}
        if not isinstance(body, dict):
            body = {}
        observed_at = int(payload.get("observedAt") or 0)

        if ctx_clear and not since_clear:
            doc.items.append(
                ChatItem(
                    item_id=f"{item_id}:clear",
                    kind="context-clear",
                    observed_at=observed_at,
                    sequence=seq_i,
                )
            )

        if kind == "message":
            msg_role = str(role or body.get("role") or "")
            blocks = body.get("blocks") or []
            text_parts: list[str] = []
            item_images: list[AssetRef] = []
            item_visuals: list[VisualRef] = []

            for block in blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    txt = str(block.get("text") or "")
                    if msg_role in ("user", "assistant"):
                        txt, imgs, viss = _extract_inline_images_and_visuals(txt, registry)
                        item_images.extend(imgs)
                        item_visuals.extend(viss)
                    if txt:
                        text_parts.append(txt)
                elif btype == "image-ref":
                    raw_target = str(block.get("path") or block.get("url") or "")
                    alt = str(block.get("alt") or "")
                    asset = registry.register_image(raw_target, alt)
                    if asset is not None:
                        item_images.append(asset)

            combined_text = "\n\n".join(text_parts)
            is_done = turn_completed.get(turn_item_id, True) if turn_item_id else True
            doc.items.append(
                ChatItem(
                    item_id=item_id,
                    kind="message",
                    role=msg_role,
                    text=combined_text,
                    observed_at=observed_at,
                    sequence=seq_i,
                    turn_id=str(turn_id or ""),
                    turn_item_id=str(turn_item_id or ""),
                    is_completed_turn=is_done,
                    images=item_images,
                    visuals=item_visuals,
                    meta={"hasFrom": "from" in body, "origin": body.get("origin")},
                )
            )
        elif kind == "tool-call":
            doc.items.append(
                ChatItem(
                    item_id=item_id,
                    kind="tool-call",
                    observed_at=observed_at,
                    sequence=seq_i,
                    turn_id=str(turn_id or ""),
                    turn_item_id=str(turn_item_id or ""),
                    is_completed_turn=turn_completed.get(turn_item_id, True) if turn_item_id else True,
                    text=_extract_tool_output(body, dj, ob),
                    meta={
                        "name": str(body.get("name") or "tool"),
                        "input": body.get("input"),
                        "state": str(body.get("state") or ""),
                        "exitCode": body.get("exitCode"),
                    },
                )
            )
        elif kind == "diff":
            doc.items.append(
                ChatItem(
                    item_id=item_id,
                    kind="diff",
                    observed_at=observed_at,
                    sequence=seq_i,
                    turn_id=str(turn_id or ""),
                    turn_item_id=str(turn_item_id or ""),
                    is_completed_turn=turn_completed.get(turn_item_id, True) if turn_item_id else True,
                    text=_extract_diff_patch(body, dj, ob),
                    meta={"path": str(body.get("path") or "")},
                )
            )
        elif kind == "question":
            doc.items.append(
                ChatItem(
                    item_id=item_id,
                    kind="question",
                    observed_at=observed_at,
                    sequence=seq_i,
                    turn_id=str(turn_id or ""),
                    turn_item_id=str(turn_item_id or ""),
                    meta={
                        "question": body.get("question"),
                        "questions": body.get("questions") or [],
                        "resolution": body.get("resolution"),
                    },
                )
            )
        elif kind in ("bot-item-note", "agent-handoff"):
            doc.items.append(
                ChatItem(
                    item_id=item_id,
                    kind=kind,
                    observed_at=observed_at,
                    sequence=seq_i,
                    turn_id=str(turn_id or ""),
                    turn_item_id=str(turn_item_id or ""),
                    meta=body,
                )
            )

    # Recover migrated user image attachments from agent_session_attachment_claims
    has_claims_tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_session_attachment_claims'"
    ).fetchone()
    if has_claims_tbl:
        claims = conn.execute(
            "SELECT upload_id, claimed_at FROM agent_session_attachment_claims WHERE session_id=? ORDER BY claimed_at ASC",
            (session_id,),
        ).fetchall()
        if claims:
            already_attached = {
                str(Path(a.source_path).resolve()).lower()
                if sys.platform == "win32"
                else str(Path(a.source_path).resolve())
                for a in registry.assets
            }
            user_msgs = [
                it
                for it in doc.items
                if it.kind == "message" and it.role == "user" and it.observed_at > 0
            ]
            if user_msgs:
                att_root = user_data_dir / "agent-session-attachments"
                for upload_id, claimed_at in claims:
                    upload_dir = att_root / str(upload_id or "")
                    if not upload_dir.is_dir():
                        continue
                    claimed_ms = int(claimed_at or 0)
                    best_msg = min(user_msgs, key=lambda m: abs(m.observed_at - claimed_ms))
                    if abs(best_msg.observed_at - claimed_ms) > 15_000:
                        continue
                    existing_ids = {img.asset_id for img in best_msg.images}
                    for img_file in sorted(upload_dir.iterdir(), key=lambda p: p.name):
                        if not img_file.is_file() or img_file.suffix.lower() not in IMAGE_EXTENSIONS:
                            continue
                        norm_path = (
                            str(img_file.resolve()).lower()
                            if sys.platform == "win32"
                            else str(img_file.resolve())
                        )
                        if norm_path in already_attached:
                            continue
                        asset = registry.register_image(str(img_file), "")
                        if asset is not None and asset.asset_id not in existing_ids:
                            best_msg.images.append(asset)
                            existing_ids.add(asset.asset_id)
                            already_attached.add(norm_path)

    doc.assets = registry.assets
    doc.visuals = registry.visuals
    return doc


def _load_from_jsonl_fallback(
    search_db: Path,
    target: str,
    user_data_dir: Path,
) -> SessionDocument:
    conn = _connect_readonly(search_db)
    try:
        row = conn.execute(
            "SELECT session_id, agent, file_path, title, branch, created_at, updated_at FROM sessions WHERE session_id=? LIMIT 1",
            (target,),
        ).fetchone()
        if not row:
            rows = conn.execute(
                "SELECT session_id, agent, file_path, title, branch, created_at, updated_at FROM sessions WHERE session_id LIKE ? LIMIT 5",
                (target + "%",),
            ).fetchall()
            if len(rows) == 1:
                row = rows[0]
            elif len(rows) > 1:
                raise ValueError(f"Ambiguous session prefix '{target}': matches {', '.join(r[0] for r in rows)}")
        if not row:
            raise KeyError(f"Session '{target}' not found in domain DB or session-search index.")
        sid, agent, file_path, title, branch, created_at, updated_at = row
    finally:
        conn.close()

    doc = SessionDocument(
        session_id=str(sid),
        provider=str(agent or "unknown"),
        title=str(title or "").strip() or f"CLI Session {str(sid)[:8]}",
        source="session-search",
        created_at=_parse_iso_ms(created_at),
        updated_at=_parse_iso_ms(updated_at),
        branch=str(branch or ""),
    )

    p = Path(str(file_path))
    if not p.is_file():
        raise FileNotFoundError(f"Transcript file does not exist: {p}")

    registry = _AssetRegistry(user_data_dir, str(sid))
    seq = 0
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, raw_line in enumerate(fh):
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            ts = _parse_iso_ms(obj.get("timestamp") or obj.get("created_at"))
            otype = obj.get("type")

            if agent == "claude" and otype in ("user", "assistant"):
                msg = obj.get("message") or {}
                content = msg.get("content")
                if isinstance(content, str):
                    txt, imgs, viss = _extract_inline_images_and_visuals(content, registry)
                    seq += 1
                    doc.items.append(
                        ChatItem(
                            item_id=str(obj.get("uuid") or f"cl-{idx}"),
                            kind="message",
                            role=otype,
                            text=txt,
                            observed_at=ts,
                            sequence=seq,
                            images=imgs,
                            visuals=viss,
                        )
                    )
                elif isinstance(content, list):
                    txt_buf: list[str] = []
                    for blk in content:
                        if not isinstance(blk, dict):
                            continue
                        bt = blk.get("type")
                        if bt == "text":
                            txt_buf.append(str(blk.get("text") or ""))
                        elif bt == "thinking":
                            seq += 1
                            doc.items.append(
                                ChatItem(
                                    item_id=f"cl-think-{idx}-{seq}",
                                    kind="message",
                                    role="reasoning",
                                    text=str(blk.get("thinking") or ""),
                                    observed_at=ts,
                                    sequence=seq,
                                )
                            )
                        elif bt == "tool_use":
                            seq += 1
                            doc.items.append(
                                ChatItem(
                                    item_id=f"cl-tool-{idx}-{seq}",
                                    kind="tool-call",
                                    observed_at=ts,
                                    sequence=seq,
                                    meta={"name": str(blk.get("name") or "tool"), "input": blk.get("input")},
                                )
                            )
                    if txt_buf:
                        joined, imgs, viss = _extract_inline_images_and_visuals("\n\n".join(txt_buf), registry)
                        seq += 1
                        doc.items.append(
                            ChatItem(
                                item_id=str(obj.get("uuid") or f"cl-{idx}"),
                                kind="message",
                                role=otype,
                                text=joined,
                                observed_at=ts,
                                sequence=seq,
                                images=imgs,
                                visuals=viss,
                            )
                        )

            elif agent == "codex" and otype == "response_item":
                pl = obj.get("payload") or {}
                pt = pl.get("type")
                role = pl.get("role")
                if pt == "message" and role in ("user", "assistant"):
                    parts = []
                    for blk in pl.get("content") or []:
                        if isinstance(blk, dict) and isinstance(blk.get("text"), str):
                            parts.append(blk["text"])
                    joined, imgs, viss = _extract_inline_images_and_visuals("\n\n".join(parts), registry)
                    if joined or imgs or viss:
                        seq += 1
                        doc.items.append(
                            ChatItem(
                                item_id=str(pl.get("id") or f"cx-{idx}"),
                                kind="message",
                                role=role,
                                text=joined,
                                observed_at=ts,
                                sequence=seq,
                                images=imgs,
                                visuals=viss,
                            )
                        )
                elif pt == "reasoning":
                    summary = " ".join(
                        str(s.get("text") or "") for s in (pl.get("summary") or []) if isinstance(s, dict)
                    ).strip()
                    if summary:
                        seq += 1
                        doc.items.append(
                            ChatItem(
                                item_id=f"cx-r-{idx}",
                                kind="message",
                                role="reasoning",
                                text=summary,
                                observed_at=ts,
                                sequence=seq,
                            )
                        )
                elif pt == "function_call":
                    seq += 1
                    doc.items.append(
                        ChatItem(
                            item_id=f"cx-tc-{idx}",
                            kind="tool-call",
                            observed_at=ts,
                            sequence=seq,
                            meta={"name": str(pl.get("name") or "tool"), "input": pl.get("arguments")},
                        )
                    )

            elif agent == "antigravity":
                if otype == "USER_INPUT":
                    txt, imgs, viss = _extract_inline_images_and_visuals(str(obj.get("content") or ""), registry)
                    seq += 1
                    doc.items.append(
                        ChatItem(
                            item_id=f"ag-u-{idx}",
                            kind="message",
                            role="user",
                            text=txt,
                            observed_at=ts,
                            sequence=seq,
                            images=imgs,
                            visuals=viss,
                        )
                    )
                elif otype == "PLANNER_RESPONSE":
                    thinking = str(obj.get("thinking") or "").strip()
                    if thinking:
                        seq += 1
                        doc.items.append(
                            ChatItem(
                                item_id=f"ag-r-{idx}",
                                kind="message",
                                role="reasoning",
                                text=thinking,
                                observed_at=ts,
                                sequence=seq,
                            )
                        )
                    for tc in obj.get("tool_calls") or []:
                        if isinstance(tc, dict):
                            seq += 1
                            doc.items.append(
                                ChatItem(
                                    item_id=f"ag-tc-{idx}-{seq}",
                                    kind="tool-call",
                                    observed_at=ts,
                                    sequence=seq,
                                    meta={"name": str(tc.get("name") or "tool"), "input": tc.get("arguments")},
                                )
                            )
                    content = str(obj.get("content") or "").strip()
                    if content:
                        txt, imgs, viss = _extract_inline_images_and_visuals(content, registry)
                        seq += 1
                        doc.items.append(
                            ChatItem(
                                item_id=f"ag-a-{idx}",
                                kind="message",
                                role="assistant",
                                text=txt,
                                observed_at=ts,
                                sequence=seq,
                                images=imgs,
                                visuals=viss,
                            )
                        )

    doc.assets = registry.assets
    doc.visuals = registry.visuals
    return doc


def load_session(
    session_target: str,
    user_data_dir: str | Path | None = None,
    *,
    since_clear: bool = False,
) -> SessionDocument:
    """Load an Orca session by 'current', exact ID, or unique ID prefix."""
    root = resolve_orca_user_data_dir(user_data_dir)
    target = resolve_current_session_id() if session_target == "current" else session_target.strip()
    if not target:
        raise ValueError("Session target cannot be empty.")

    domain_db = root / "agent-session-domain.db"
    if domain_db.is_file():
        conn = _connect_readonly(domain_db)
        try:
            resolved_id = _resolve_domain_session_id(conn, target)
            if resolved_id:
                return _load_from_domain_db(conn, resolved_id, root, since_clear=since_clear)
        finally:
            conn.close()

    search_db = root / "ai-vault" / "session-search.sqlite"
    if search_db.is_file():
        return _load_from_jsonl_fallback(search_db, target, root)

    raise FileNotFoundError(f"Neither agent-session-domain.db nor session-search.sqlite found under {root}")


def lookup_session_execution_host(
    session_target: str,
    user_data_dir: str | Path | None = None,
) -> str | None:
    """Look up the remote executionHostId for a session in local profile-state.db."""
    target = (session_target or "").strip()
    if not target or target == "current":
        return None
    root = resolve_orca_user_data_dir(user_data_dir)
    profiles_dir = root / "profiles"
    if not profiles_dir.is_dir():
        return None

    like_pat = f"%{target}%"
    for profile_db in sorted(profiles_dir.glob("*/profile-state.db")):
        if not profile_db.is_file():
            continue
        conn = _connect_readonly(profile_db)
        try:
            for part_key, payload in conn.execute(
                "SELECT part_key, payload FROM profile_state_document_parts "
                "WHERE domain='workspaceSessionsByHostId' AND payload LIKE ?",
                (like_pat,),
            ):
                try:
                    data = json.loads(payload)
                except Exception:
                    continue
                items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    ent = str(item.get("entityId") or "")
                    tid = str(item.get("id") or "")
                    if (
                        ent == target
                        or ent.startswith(target)
                        or tid == f"structured-agent-session-{target}"
                        or tid.startswith(f"structured-agent-session-{target}")
                    ):
                        host = str(item.get("executionHostId") or "").strip()
                        if host and host != "local":
                            return host
                try:
                    pk = json.loads(part_key)
                except Exception:
                    pk = None
                if isinstance(pk, list) and pk and isinstance(pk[0], str) and pk[0] != "local":
                    return pk[0]
        finally:
            conn.close()
    return None
