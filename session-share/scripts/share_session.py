#!/usr/bin/env python3
"""CLI entrypoint for session-share."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from codex_reader import has_session as has_codex_session, list_codex_sessions, load_codex_session  # noqa: E402
from home_renderer import (  # noqa: E402
    diagnose_cjk_pixel_font_warnings,
    render_homepage_bundle,
    resolve_homepage_data,
)
from orca_reader import (  # noqa: E402
    list_sessions,
    load_session,
    lookup_session_execution_host,
    resolve_current_session_id,
    resolve_orca_user_data_dir,
)
from publishers import (  # noqa: E402
    SITE_DIR_NAME,
    LocalPreviewPublisher,
    create_publisher,
    generate_slug,
    validate_slug,
)
from remote_source import (  # noqa: E402
    export_remote_bundle,
    list_remote_sessions,
    list_remote_turns,
    resolve_remote_source,
)
from renderer import DEFAULT_STYLE, VALID_STYLES, render_bundle  # noqa: E402
from sanitizer import VALID_MODES, sanitize_session, summarize_session_stats  # noqa: E402
from t3_reader import has_thread, list_t3_threads, load_t3_session, require_db  # noqa: E402
from turn_range import build_turns, find_turns, slice_session, turn_row  # noqa: E402

DEFAULT_CONFIG_PATH = Path.home() / ".orca" / "session-share.json"
DEFAULT_LEDGER_PATH = Path.home() / ".orca" / "session-share-ledger.json"
DEFAULT_PREVIEW_DIR = Path.home() / ".orca" / "session-share-previews"
VALID_HOSTS = ("auto", "orca", "t3", "codex")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


class RangeRequiredError(ValueError):
    """`publish` was called without saying which part of the session to share."""

    payload = {"needsRange": True}

    def __init__(self) -> None:
        super().__init__(
            "Choose what to share first: --from/--to (words from the question, or turn numbers), "
            "--date today|YYYY-MM-DD, or --all for the whole session. Run `turns` to list the turns."
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _load_json_file(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json_file(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _load_config(config_path: Path) -> dict[str, Any]:
    cfg = _load_json_file(config_path, {})
    return cfg if isinstance(cfg, dict) else {}


def _load_ledger(ledger_path: Path) -> dict[str, Any]:
    data = _load_json_file(ledger_path, {"version": 1, "shares": []})
    if not isinstance(data, dict) or not isinstance(data.get("shares"), list):
        return {"version": 1, "shares": []}
    return data


def _is_remote_source(source: str | None) -> bool:
    return (source or "auto").strip() not in ("auto", "local")


def _host_choice(host: str | None, source: str | None) -> str:
    """The --host value, checked: remote sources hold only Orca sessions."""
    choice = (host or "auto").strip().lower()
    if choice not in VALID_HOSTS:
        raise ValueError(f"Unknown host '{host}'. Choose from: {', '.join(VALID_HOSTS)}")
    if choice == "codex" and _is_remote_source(source):
        raise ValueError("Codex sessions are local. Use --source local.")
    if choice == "t3" and _is_remote_source(source):
        raise ValueError(
            "Remote sources hold Orca sessions; T3 Code threads are read from this machine. "
            "Drop --source or use --host orca."
        )
    return choice


def _resolve_host(host: str | None, session_target: str, t3_home: str | None, source: str | None = None) -> str:
    """Select explicit or local thread hosts before falling back to Orca."""
    choice = _host_choice(host, source)
    if choice != "auto":
        return choice
    if _is_remote_source(source):
        return "orca"
    if session_target == "current":
        if os.environ.get("T3CODE_THREAD_ID", "").strip():
            return "t3"
        return "codex" if os.environ.get("CODEX_THREAD_ID", "").strip() else "orca"
    if has_thread(session_target, t3_home):
        return "t3"
    return "codex" if has_codex_session(session_target) else "orca"


def _running_inside(session_id: str) -> bool:
    """True when this command runs inside that conversation, so its newest turn
    is the request being handled right now."""
    if os.environ.get("CODEX_THREAD_ID", "").strip() == session_id:
        return True
    if os.environ.get("T3CODE_THREAD_ID", "").strip() == session_id:
        return True
    try:
        return resolve_current_session_id() == session_id
    except Exception:
        return False


def _range_spec_from_args(args: argparse.Namespace) -> dict[str, Any] | None:
    spec: dict[str, Any] = {}
    if getattr(args, "all", False):
        spec["all"] = True
    for key, attr in (("from", "range_from"), ("to", "range_to"), ("date", "date")):
        value = getattr(args, attr, None)
        if value is not None and str(value).strip():
            spec[key] = str(value).strip()
    return spec or None


def _should_strip_last(session_target: str, keep_last_turn: bool) -> bool:
    """Drop the trailing "share this" turn when exporting from inside the conversation."""
    return session_target == "current" and not keep_last_turn


def _load_local_doc(
    host: str,
    session_target: str,
    user_data_dir: str | None,
    t3_home: str | None,
    since_clear: bool,
):
    if host == "codex":
        return load_codex_session(session_target, since_clear=since_clear)
    if host == "t3":
        return load_t3_session(session_target, t3_home)
    return load_session(session_target, user_data_dir, since_clear=since_clear)


def _run_on_source(
    *,
    host: str,
    session_target: str,
    source: str | None,
    config: dict[str, Any],
    user_data_dir: str | None,
    local: Callable[[], Any],
    remote: Callable[[str, dict[str, Any]], Any],
    before_remote: Callable[[], None] | None = None,
) -> tuple[Any, str]:
    """Run `local()` or `remote(key, cfg)` for the session; returns (result, source key).

    Codex and T3 Code threads are always read locally (`_host_choice` refuses a remote
    source for them). Orca sessions follow `--source`: 'local', a remoteSources
    key, or 'auto' (local first, then the paired host).
    """
    src = (source or "auto").strip()
    if host in ("t3", "codex"):
        return local(), "local"
    if src == "local":
        return local(), "local"
    if src != "auto":
        resolved = resolve_remote_source(config, src)
        if not resolved:
            raise KeyError(f"Remote source '{src}' is not configured in session-share.json.")
        resolved_key, source_cfg = resolved
        return remote(resolved_key, source_cfg), resolved_key

    try:
        return local(), "local"
    except (KeyError, FileNotFoundError) as local_exc:
        if session_target == "current":
            raise

        exec_host = lookup_session_execution_host(session_target, user_data_dir)
        if exec_host:
            resolved = resolve_remote_source(config, exec_host)
            if resolved:
                resolved_key, source_cfg = resolved
                return remote(resolved_key, source_cfg), resolved_key
            raise KeyError(
                f"Session '{session_target}' belongs to remote host '{exec_host}', "
                "which is not configured under remoteSources in session-share.json."
            ) from local_exc

        remote_sources = config.get("remoteSources")
        if isinstance(remote_sources, dict):
            for r_key, r_cfg in remote_sources.items():
                if not isinstance(r_cfg, dict):
                    continue
                if before_remote is not None:
                    before_remote()
                try:
                    return remote(str(r_key), r_cfg), str(r_key)
                except Exception as exc:
                    # Try the next host only when this one lacks the session; a range
                    # error carries a payload, and its text may quote "not found".
                    if not getattr(exc, "payload", None) and "not found" in str(exc).lower():
                        continue
                    raise
        raise local_exc


def _export_local_bundle(
    *,
    host: str,
    session_target: str,
    user_data_dir: str | None,
    t3_home: str | None,
    mode: str,
    style: str = DEFAULT_STYLE,
    redact: bool,
    strip_last_turn: bool,
    since_clear: bool,
    title_override: str | None,
    range_spec: dict[str, Any] | None,
    out_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
    raw_doc = _load_local_doc(host, session_target, user_data_dir, t3_home, since_clear)
    clean_doc, redaction_report = sanitize_session(
        raw_doc,
        mode=mode,
        redact=redact,
        strip_last_turn=strip_last_turn,
        title_override=title_override,
    )
    clean_doc, range_info = slice_session(clean_doc, range_spec)
    if host == "codex" and not title_override:
        # The original thread title can reveal a question outside the selected range.
        clean_doc.title = range_info["summary"]["fromQuestion"] or "Codex"
    render_bundle(clean_doc, out_dir, mode=mode, style=style)
    stats = summarize_session_stats(clean_doc)
    if host == "codex":
        stats["processImages"] = sum(len(it.images) for it in clean_doc.items if it.kind == "tool-call")
    doc_meta = {
        "session_id": clean_doc.session_id,
        "provider": clean_doc.provider,
        "title": clean_doc.title,
        "host": clean_doc.host,
        "range": range_info["summary"],
        "rangeSpec": range_info["spec"],
    }
    return doc_meta, redaction_report.to_dict(), stats


def _build_sanitized_bundle(
    *,
    host: str,
    session_target: str,
    user_data_dir: str | None,
    t3_home: str | None,
    source: str | None,
    config: dict[str, Any],
    mode: str,
    style: str = DEFAULT_STYLE,
    redact: bool,
    strip_last_turn: bool,
    since_clear: bool,
    title_override: str | None,
    range_spec: dict[str, Any] | None,
    out_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int], str]:
    def local() -> Any:
        return _export_local_bundle(
            host=host,
            session_target=session_target,
            user_data_dir=user_data_dir,
            t3_home=t3_home,
            mode=mode,
            style=style,
            redact=redact,
            strip_last_turn=strip_last_turn,
            since_clear=since_clear,
            title_override=title_override,
            range_spec=range_spec,
            out_dir=out_dir,
        )

    def remote(_key: str, source_cfg: dict[str, Any]) -> Any:
        return export_remote_bundle(
            source_cfg,
            session_target=session_target,
            mode=mode,
            style=style,
            redact=redact,
            keep_last_turn=not strip_last_turn,
            strip_last_turn=strip_last_turn,
            since_clear=since_clear,
            title_override=title_override,
            range_spec=range_spec,
            out_dir=out_dir,
            scripts_dir=SCRIPTS_DIR,
        )

    def reset_out_dir() -> None:
        if out_dir.exists():
            shutil.rmtree(out_dir)

    (doc_meta, rep, stats), source_key = _run_on_source(
        host=host,
        session_target=session_target,
        source=source,
        config=config,
        user_data_dir=user_data_dir,
        local=local,
        remote=remote,
        before_remote=reset_out_dir,
    )
    return doc_meta, rep, stats, source_key


def _format_updated_iso(ms: Any) -> str:
    if not ms:
        return ""
    return (
        datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )


def short_id(session_id: str) -> str:
    """Eight characters that `--session` accepts: the start of the last UUID in the ID."""
    found = _UUID_RE.findall(session_id)
    return (found[-1] if found else session_id)[:8]


def _describe_range_line(rng: dict[str, Any] | None) -> str:
    if not rng:
        return ""
    if rng.get("wholeSession"):
        return f"Range: whole session ({rng.get('count')} turns)"
    return (
        f"Range: turns {rng.get('from')}-{rng.get('to')} of {rng.get('total')}: "
        f"「{rng.get('fromQuestion')}」 → 「{rng.get('toQuestion')}」"
    )


def _cmd_list(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    src = (getattr(args, "source", None) or "local").strip()
    host = _host_choice(getattr(args, "host", None), src)
    warnings: list[str] = []
    if _is_remote_source(src):
        resolved = resolve_remote_source(cfg, src)
        if not resolved:
            raise KeyError(f"Remote source '{src}' is not configured in session-share.json.")
        resolved_key, source_cfg = resolved
        raw_rows = list_remote_sessions(
            source_cfg,
            limit=args.limit,
            query=args.search,
            include_cli_fallback=not args.no_cli_fallback,
            scripts_dir=SCRIPTS_DIR,
        )
        rows = [
            {
                **r,
                "host": "orca",
                "sourceHost": resolved_key,
                "updatedIso": _format_updated_iso(r.get("updatedAt")),
            }
            for r in raw_rows
        ]
    else:
        listers = {
            "orca": lambda: list_sessions(
                args.user_data_dir,
                limit=args.limit,
                query=args.search,
                include_cli_fallback=not args.no_cli_fallback,
            ),
            "codex": lambda: list_codex_sessions(limit=args.limit, query=args.search),
            "t3": lambda: list_t3_threads(args.t3_home, limit=args.limit, query=args.search),
        }
        if host == "t3":
            require_db(args.t3_home)  # say where T3 Code was looked for instead of listing nothing
        summaries = []
        for name, lister in listers.items():
            if host not in ("auto", name):
                continue
            try:
                summaries.extend(lister())
            except Exception as exc:
                # With --host auto, one app's unreadable data must not hide the other's sessions.
                if host != "auto":
                    raise
                warnings.append(f"{name}: {exc}")
        summaries.sort(key=lambda s: s.updated_at, reverse=True)
        rows = [
            {
                "sessionId": s.session_id,
                "host": s.host,
                "provider": s.provider,
                "title": s.title,
                "source": s.source,
                "sourceHost": "local",
                "messageCount": s.message_count,
                "updatedAt": s.updated_at,
                "updatedIso": _format_updated_iso(s.updated_at),
            }
            for s in summaries[: args.limit]
        ]
    if args.json:
        payload: dict[str, Any] = {"ok": True, "sessions": rows}
        if warnings:
            payload["warnings"] = warnings
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    if not rows:
        print("No sessions found.")
        return 0
    for r in rows:
        print(
            f"{short_id(r['sessionId'])}  [{r.get('host', 'orca'):4}] [{r['provider']:11}]  {r['updatedIso']:16}  "
            f"msgs={r['messageCount']:<4}  {r['title']}"
        )
    return 0


def _cmd_turns(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    host = _resolve_host(args.host, args.session, args.t3_home, args.source)
    strip_last = _should_strip_last(args.session, args.keep_last_turn)

    def local() -> dict[str, Any]:
        raw_doc = _load_local_doc(host, args.session, args.user_data_dir, args.t3_home, args.since_clear)
        clean_doc, _ = sanitize_session(raw_doc, mode="clean", redact=True, strip_last_turn=strip_last)
        turns = build_turns(clean_doc)
        payload: dict[str, Any] = {
            "sessionId": clean_doc.session_id,
            "host": clean_doc.host,
            "provider": clean_doc.provider,
            "title": clean_doc.title,
            "turnCount": len(turns),
        }
        if args.search:
            payload["matches"] = find_turns(turns, args.search)
        else:
            payload["turns"] = [turn_row(t) for t in turns]
        return payload

    def remote(_key: str, source_cfg: dict[str, Any]) -> dict[str, Any]:
        return list_remote_turns(
            source_cfg,
            session_target=args.session,
            strip_last_turn=strip_last,
            since_clear=args.since_clear,
            search=args.search,
            scripts_dir=SCRIPTS_DIR,
        )

    result, source_key = _run_on_source(
        host=host,
        session_target=args.session,
        source=args.source,
        config=cfg,
        user_data_dir=args.user_data_dir,
        local=local,
        remote=remote,
    )
    payload = {"ok": True, "action": "turns", **result, "sourceHost": source_key}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"{payload.get('title')}  ({payload.get('host')}, {payload.get('turnCount')} turns)")
    for row in payload.get("matches") or payload.get("turns") or []:
        score = f"  score={row['score']}" if "score" in row else ""
        print(f"{row['index']:>4}  {row['time']:11}  {row['question']}{score}")
    return 0


def _cmd_preview(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    mode = args.mode or str(cfg.get("defaultMode") or "clean")
    style = getattr(args, "style", None) or str(cfg.get("defaultStyle") or DEFAULT_STYLE)
    slug = generate_slug() if not args.slug else validate_slug(args.slug)
    out_dir = Path(args.out).expanduser().resolve() if args.out else (DEFAULT_PREVIEW_DIR / slug)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    host = _resolve_host(args.host, args.session, args.t3_home, getattr(args, "source", None))

    doc_meta, report_dict, stats, source_host = _build_sanitized_bundle(
        host=host,
        session_target=args.session,
        user_data_dir=args.user_data_dir,
        t3_home=args.t3_home,
        source=getattr(args, "source", None),
        config=cfg,
        mode=mode,
        style=style,
        redact=not args.no_redact,
        strip_last_turn=_should_strip_last(args.session, args.keep_last_turn),
        since_clear=args.since_clear,
        title_override=args.title,
        range_spec=_range_spec_from_args(args),
        out_dir=out_dir,
    )
    index_path = out_dir / "index.html"
    payload = {
        "ok": True,
        "action": "preview",
        "sessionId": doc_meta["session_id"],
        "host": doc_meta.get("host") or host,
        "provider": doc_meta["provider"],
        "title": doc_meta["title"],
        "sourceHost": source_host,
        "mode": mode,
        "style": style,
        "slug": slug,
        "range": doc_meta.get("range"),
        "previewDir": str(out_dir),
        "indexPath": str(index_path),
        "previewUrl": index_path.as_uri(),
        "stats": stats,
        "redaction": report_dict,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Preview ready: {index_path}")
        print(f"Title: {doc_meta['title']} ({doc_meta['provider']}, source={source_host}, mode={mode})")
        print(_describe_range_line(doc_meta.get("range")))
        print(f"Stats: {stats}")
        print(f"Redactions: {report_dict}")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    ledger_path = Path(args.ledger)
    cfg = _load_config(cfg_path)
    mode = args.mode or str(cfg.get("defaultMode") or "clean")
    style = getattr(args, "style", None) or str(cfg.get("defaultStyle") or DEFAULT_STYLE)
    publisher_name = args.publisher or str(cfg.get("defaultPublisher") or "local-preview")
    slug = validate_slug(args.slug) if args.slug else generate_slug()
    range_spec = getattr(args, "stored_range", None) or _range_spec_from_args(args)
    if range_spec is None:
        raise RangeRequiredError()
    host = _resolve_host(getattr(args, "host", None), args.session, args.t3_home, getattr(args, "source", None))
    strip_last = getattr(args, "stored_strip_last", None)
    if strip_last is None:
        strip_last = _should_strip_last(args.session, args.keep_last_turn)

    with tempfile.TemporaryDirectory(prefix="orca-share-") as tmp_dir:
        bundle_dir = Path(tmp_dir) / slug
        doc_meta, report_dict, stats, source_host = _build_sanitized_bundle(
            host=host,
            session_target=args.session,
            user_data_dir=args.user_data_dir,
            t3_home=args.t3_home,
            source=getattr(args, "source", None),
            config=cfg,
            mode=mode,
            style=style,
            redact=not args.no_redact,
            strip_last_turn=strip_last,
            since_clear=args.since_clear,
            title_override=args.title,
            range_spec=range_spec,
            out_dir=bundle_dir,
        )
        publisher = create_publisher(publisher_name, cfg, DEFAULT_PREVIEW_DIR)
        pub_res = publisher.publish(bundle_dir, slug)

    final_slug = str(pub_res.get("slug") or slug)
    now = _now_iso()
    ledger = _load_ledger(ledger_path)
    shares: list[dict[str, Any]] = ledger["shares"]
    existing = next((s for s in shares if s.get("slug") == final_slug and s.get("status") != "revoked"), None)
    entry = {
        "slug": final_slug,
        "sessionId": doc_meta["session_id"],
        "host": doc_meta.get("host") or host,
        "provider": doc_meta["provider"],
        "title": doc_meta["title"],
        "sourceHost": source_host,
        "mode": mode,
        "style": style,
        "publisher": publisher_name,
        "url": pub_res.get("url"),
        "status": "active",
        "range": doc_meta.get("range"),
        "rangeSpec": doc_meta.get("rangeSpec") or range_spec,
        "stripLastTurn": strip_last,
        "stats": stats,
        "redaction": report_dict,
        "createdAt": existing.get("createdAt") if existing else now,
        "updatedAt": now,
    }
    if existing:
        existing.update(entry)
    else:
        shares.insert(0, entry)
    _save_json_file(ledger_path, ledger)

    payload = {
        "ok": True,
        "action": "publish",
        "entry": entry,
        "publishResult": pub_res,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Published: {entry['url']}")
        print(f"Slug: {final_slug} | Source: {source_host} | Mode: {mode} | Publisher: {publisher_name}")
        print(_describe_range_line(entry.get("range")))
        print(f"Stats: {stats}")
        print(f"Redactions: {report_dict}")
        for w in pub_res.get("warnings") or []:
            print(f"WARNING: {w}")
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    ledger_path = Path(args.ledger)
    ledger = _load_ledger(ledger_path)
    entry = next((s for s in ledger["shares"] if s.get("slug") == slug and s.get("status") != "revoked"), None)
    if not entry:
        raise KeyError(f"Active share '{slug}' not found in ledger {ledger_path}.")

    args.session = entry["sessionId"]
    args.mode = args.mode or entry.get("mode") or "clean"
    args.style = getattr(args, "style", None) or entry.get("style")
    args.publisher = args.publisher or entry.get("publisher")
    args.title = args.title or entry.get("title")
    args.source = getattr(args, "source", None) or entry.get("sourceHost")
    args.host = getattr(args, "host", None) or entry.get("host") or "auto"
    # A new range on the command line wins; otherwise keep the shared turns.
    # Shares made before ranges existed covered the whole session.
    args.stored_range = _range_spec_from_args(args) or entry.get("rangeSpec") or {"all": True}
    # Refreshed from inside its own conversation, a share made there drops the
    # newest turn again: the "update this" request. Run from anywhere else, that
    # turn is ordinary conversation and stays.
    args.stored_strip_last = (
        bool(entry.get("stripLastTurn")) and not args.keep_last_turn and _running_inside(str(entry["sessionId"]))
    )
    args.slug = slug
    return _cmd_publish(args)


def _cmd_revoke(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    cfg = _load_config(Path(args.config))
    ledger_path = Path(args.ledger)
    ledger = _load_ledger(ledger_path)
    entry = next((s for s in ledger["shares"] if s.get("slug") == slug), None)
    publisher_name = args.publisher or (entry.get("publisher") if entry else None) or str(
        cfg.get("defaultPublisher") or "local-preview"
    )
    publisher = create_publisher(publisher_name, cfg, DEFAULT_PREVIEW_DIR)
    rev_res = publisher.revoke(slug)

    if entry:
        entry["status"] = "revoked"
        entry["revokedAt"] = _now_iso()
        _save_json_file(ledger_path, ledger)

    payload = {"ok": True, "action": "revoke", "slug": slug, "result": rev_res}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Revoked {slug} via {publisher_name}: removed={rev_res.get('removed')}")
    return 0


def _cmd_ledger(args: argparse.Namespace) -> int:
    ledger = _load_ledger(Path(args.ledger))
    shares = ledger.get("shares") or []
    if not args.all:
        shares = [s for s in shares if s.get("status") != "revoked"]
    if args.json:
        print(json.dumps({"ok": True, "shares": shares}, ensure_ascii=False, indent=2))
        return 0
    if not shares:
        print("No recorded shares.")
        return 0
    for s in shares:
        print(
            f"{s.get('slug')}  [{s.get('status')}]  {s.get('publisher')}  "
            f"{s.get('url')}  ({s.get('title')})"
        )
    return 0


def _cmd_preview_home(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    ledger = _load_ledger(Path(args.ledger))
    home_cfg, warnings = resolve_homepage_data(
        cfg,
        ledger,
        style_override=getattr(args, "style", None),
        strict=bool(getattr(args, "strict", False)),
    )
    preview_root = Path(args.out).expanduser() if args.out else DEFAULT_PREVIEW_DIR
    with tempfile.TemporaryDirectory(prefix="orca-home-preview-") as tmp_dir:
        bundle_dir = Path(tmp_dir) / SITE_DIR_NAME
        render_homepage_bundle(home_cfg, bundle_dir)
        font_warnings = diagnose_cjk_pixel_font_warnings(bundle_dir / "assets")
        pub_res = LocalPreviewPublisher(preview_root).publish_site(bundle_dir)

    site_dir = Path(pub_res["localPath"])
    index_path = site_dir / "index.html"
    files = sorted(p.relative_to(site_dir).as_posix() for p in site_dir.rglob("*") if p.is_file())
    all_warnings = [*warnings, *font_warnings, *(pub_res.get("warnings") or [])]
    payload = {
        "ok": True,
        "action": "preview-home",
        "siteTitle": home_cfg.site_title,
        "style": home_cfg.default_style,
        "repoUrl": home_cfg.repo_url,
        "featuredCount": len(home_cfg.featured),
        "featured": [d.to_dict() for d in home_cfg.featured],
        "previewDir": str(site_dir),
        "indexPath": str(index_path),
        "previewUrl": pub_res["url"],
        "files": files,
        "warnings": all_warnings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for w in all_warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        print(f"Homepage preview ready: {index_path}")
        print(f"Style: {home_cfg.default_style} | Featured demos: {len(home_cfg.featured)}")
    return 0


def _cmd_publish_home(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    ledger = _load_ledger(Path(args.ledger))
    home_cfg, warnings = resolve_homepage_data(
        cfg,
        ledger,
        style_override=getattr(args, "style", None),
        strict=bool(getattr(args, "strict", False)),
    )
    publisher_name = args.publisher or str(cfg.get("defaultPublisher") or "local-preview")
    publisher = create_publisher(publisher_name, cfg, DEFAULT_PREVIEW_DIR)
    with tempfile.TemporaryDirectory(prefix="orca-home-") as tmp_dir:
        bundle_dir = Path(tmp_dir) / SITE_DIR_NAME
        render_homepage_bundle(home_cfg, bundle_dir)
        font_warnings = diagnose_cjk_pixel_font_warnings(bundle_dir / "assets")
        pub_res = publisher.publish_site(bundle_dir)

    all_warnings = [*warnings, *font_warnings, *(pub_res.get("warnings") or [])]
    payload = {
        "ok": True,
        "action": "publish-home",
        "siteTitle": home_cfg.site_title,
        "style": home_cfg.default_style,
        "repoUrl": home_cfg.repo_url,
        "publisher": publisher_name,
        "url": pub_res.get("url"),
        "featuredCount": len(home_cfg.featured),
        "featured": [d.to_dict() for d in home_cfg.featured],
        "publishResult": pub_res,
        "warnings": all_warnings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for w in all_warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        print(f"Homepage published: {pub_res.get('url')}")
        print(f"Publisher: {publisher_name} | Style: {home_cfg.default_style} | Featured demos: {len(home_cfg.featured)}")
    return 0


def _cmd_init_config(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config)
    cfg = _load_config(cfg_path)
    if not cfg:
        cfg = {
            "defaultPublisher": "local-preview",
            "defaultMode": "clean",
            "defaultStyle": DEFAULT_STYLE,
            "publishers": {},
        }
    if args.default_publisher:
        cfg["defaultPublisher"] = args.default_publisher
    if args.default_mode:
        cfg["defaultMode"] = args.default_mode
    if getattr(args, "default_style", None):
        cfg["defaultStyle"] = args.default_style
    publishers = cfg.setdefault("publishers", {})
    if args.ssh_host or args.ssh_user or args.ssh_remote_dir or args.base_url:
        ssh_cfg = publishers.setdefault("ssh-static", {})
        if args.ssh_host:
            ssh_cfg["host"] = args.ssh_host
        if args.ssh_user:
            ssh_cfg["user"] = args.ssh_user
        if args.ssh_port:
            ssh_cfg["port"] = args.ssh_port
        if args.ssh_key:
            ssh_cfg["identityFile"] = args.ssh_key
        if args.ssh_remote_dir:
            ssh_cfg["remoteDir"] = args.ssh_remote_dir
        if args.base_url:
            ssh_cfg["baseUrl"] = args.base_url.rstrip("/")
    _save_json_file(cfg_path, cfg)
    if args.json:
        print(json.dumps({"ok": True, "configPath": str(cfg_path), "config": cfg}, ensure_ascii=False, indent=2))
    else:
        print(f"Saved config to {cfg_path}")
    return 0


def _add_range_flags(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--from", dest="range_from", default=None, help="First turn: words from its question, a number, or 'first'")
    sp.add_argument("--to", dest="range_to", default=None, help="Last turn: words from its question, a number, or 'last'")
    sp.add_argument("--date", default=None, help="Only turns asked on this day: today, yesterday, or YYYY-MM-DD")
    sp.add_argument("--all", action="store_true", help="Share the whole session")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Session Share: share Codex, Orca and T3 Code sessions as self-contained static HTML.")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to session-share.json")
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER_PATH), help="Path to session-share-ledger.json")
    p.add_argument("--user-data-dir", default=None, help="Override Orca userData directory")
    p.add_argument("--t3-home", default=None, help="Override T3 Code data directory (default: $T3CODE_HOME or ~/.t3)")

    sub = p.add_subparsers(dest="command", required=True)

    sp_list = sub.add_parser("list", help="List recent Codex, Orca and T3 Code threads")
    sp_list.add_argument("--limit", type=int, default=20)
    sp_list.add_argument("--search", default=None)
    sp_list.add_argument("--source", default="local", help="'local' or remoteSources key/name")
    sp_list.add_argument("--host", default="auto", help="'auto', 'orca', 'codex', or 't3'")
    sp_list.add_argument("--no-cli-fallback", action="store_true")
    sp_list.add_argument("--json", action="store_true")
    sp_list.set_defaults(func=_cmd_list)

    sp_turns = sub.add_parser("turns", help="List a session's question/answer turns to pick a range")
    sp_turns.add_argument("--session", default="current", help="'current' or session ID / prefix")
    sp_turns.add_argument("--source", default=None, help="'auto', 'local', or remoteSources key/name")
    sp_turns.add_argument("--host", default="auto", help="'auto', 'orca', 'codex', or 't3'")
    sp_turns.add_argument("--search", default=None, help="Rank turns by how well they match these words")
    sp_turns.add_argument("--keep-last-turn", action="store_true", help="Keep trailing user trigger turn")
    sp_turns.add_argument("--since-clear", action="store_true", help="Only include items after last context clear")
    sp_turns.add_argument("--json", action="store_true")
    sp_turns.set_defaults(func=_cmd_turns)

    def _add_export_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--session", default="current", help="'current' or session ID / prefix")
        sp.add_argument("--source", default=None, help="'auto', 'local', or remoteSources key/name")
        sp.add_argument("--host", default="auto", help="'auto', 'orca', 'codex', or 't3'")
        sp.add_argument("--mode", choices=VALID_MODES, default=None, help="Export detail level")
        sp.add_argument("--style", choices=VALID_STYLES, default=None, help="Page visual skin ('pixel' default, or 'mira')")
        sp.add_argument("--title", default=None, help="Override page title")
        sp.add_argument("--keep-last-turn", action="store_true", help="Keep trailing user trigger turn")
        sp.add_argument("--since-clear", action="store_true", help="Only include items after last context clear")
        sp.add_argument("--no-redact", action="store_true", help="Disable secret and home-path scrubbing")
        sp.add_argument("--slug", default=None, help="Explicit random slug")
        sp.add_argument("--json", action="store_true")
        _add_range_flags(sp)

    sp_prev = sub.add_parser("preview", help="Export and render locally without uploading")
    _add_export_flags(sp_prev)
    sp_prev.add_argument("--out", default=None, help="Output bundle directory")
    sp_prev.set_defaults(func=_cmd_preview)

    sp_pub = sub.add_parser("publish", help="Export, render, and publish a share bundle")
    _add_export_flags(sp_pub)
    sp_pub.add_argument("--publisher", default=None, help="Override configured defaultPublisher")
    sp_pub.set_defaults(func=_cmd_publish)

    sp_upd = sub.add_parser("update", help="Re-export and atomically update an existing share slug")
    sp_upd.add_argument("slug")
    sp_upd.add_argument("--source", default=None)
    sp_upd.add_argument("--host", default=None, help="'auto', 'orca', 'codex', or 't3' (default: as recorded)")
    sp_upd.add_argument("--mode", choices=VALID_MODES, default=None)
    sp_upd.add_argument("--style", choices=VALID_STYLES, default=None)
    sp_upd.add_argument("--title", default=None)
    sp_upd.add_argument("--publisher", default=None)
    sp_upd.add_argument("--keep-last-turn", action="store_true")
    sp_upd.add_argument("--since-clear", action="store_true")
    sp_upd.add_argument("--no-redact", action="store_true")
    sp_upd.add_argument("--json", action="store_true")
    _add_range_flags(sp_upd)
    sp_upd.set_defaults(func=_cmd_update)

    sp_rev = sub.add_parser("revoke", help="Delete a published share and mark revoked in ledger")
    sp_rev.add_argument("slug")
    sp_rev.add_argument("--publisher", default=None)
    sp_rev.add_argument("--json", action="store_true")
    sp_rev.set_defaults(func=_cmd_revoke)

    sp_led = sub.add_parser("ledger", help="List recorded shares")
    sp_led.add_argument("--all", action="store_true", help="Include revoked entries")
    sp_led.add_argument("--json", action="store_true")
    sp_led.set_defaults(func=_cmd_ledger)

    sp_phome = sub.add_parser("preview-home", help="Render the standalone product homepage locally into <out>/_site without uploading")
    sp_phome.add_argument("--out", default=None, help="Preview root directory (homepage is written into <out>/_site)")
    sp_phome.add_argument("--style", choices=VALID_STYLES, default=None, help="Default visual skin ('mira' or 'pixel')")
    sp_phome.add_argument("--strict", action="store_true", help="Fail on missing/revoked featuredSlugs or invalid URLs")
    sp_phome.add_argument("--json", action="store_true")
    sp_phome.set_defaults(func=_cmd_preview_home)

    sp_pubhome = sub.add_parser("publish-home", help="Render and atomically deploy the homepage to _site/")
    sp_pubhome.add_argument("--publisher", default=None, help="Override configured defaultPublisher")
    sp_pubhome.add_argument("--style", choices=VALID_STYLES, default=None, help="Default visual skin ('mira' or 'pixel')")
    sp_pubhome.add_argument("--strict", action="store_true", help="Fail on missing/revoked featuredSlugs or invalid URLs")
    sp_pubhome.add_argument("--json", action="store_true")
    sp_pubhome.set_defaults(func=_cmd_publish_home)

    sp_cfg = sub.add_parser("init-config", help="Create or update session-share.json")
    sp_cfg.add_argument("--default-publisher", default=None)
    sp_cfg.add_argument("--default-mode", choices=VALID_MODES, default=None)
    sp_cfg.add_argument("--default-style", choices=VALID_STYLES, default=None)
    sp_cfg.add_argument("--ssh-host", default=None)
    sp_cfg.add_argument("--ssh-user", default=None)
    sp_cfg.add_argument("--ssh-port", type=int, default=None)
    sp_cfg.add_argument("--ssh-key", default=None)
    sp_cfg.add_argument("--ssh-remote-dir", default=None)
    sp_cfg.add_argument("--base-url", default=None)
    sp_cfg.add_argument("--json", action="store_true")
    sp_cfg.set_defaults(func=_cmd_init_config)

    return p


def _use_utf8_output() -> None:
    """Emit UTF-8 regardless of the Windows console code page, so agents can parse it."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _use_utf8_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        if getattr(args, "json", False):
            payload: dict[str, Any] = {"ok": False, "error": str(exc)}
            extra = getattr(exc, "payload", None)
            if isinstance(extra, dict):
                payload.update(extra)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
