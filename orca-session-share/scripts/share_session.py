#!/usr/bin/env python3
"""CLI entrypoint for orca-session-share."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from orca_reader import (  # noqa: E402
    list_sessions,
    load_session,
    lookup_session_execution_host,
    resolve_orca_user_data_dir,
)
from publishers import create_publisher, generate_slug, validate_slug  # noqa: E402
from remote_source import (  # noqa: E402
    export_remote_bundle,
    list_remote_sessions,
    resolve_remote_source,
)
from renderer import DEFAULT_STYLE, VALID_STYLES, render_bundle  # noqa: E402
from sanitizer import VALID_MODES, sanitize_session, summarize_session_stats  # noqa: E402

DEFAULT_CONFIG_PATH = Path.home() / ".orca" / "session-share.json"
DEFAULT_LEDGER_PATH = Path.home() / ".orca" / "session-share-ledger.json"
DEFAULT_PREVIEW_DIR = Path.home() / ".orca" / "session-share-previews"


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


def _export_local_bundle(
    *,
    session_target: str,
    user_data_dir: str | None,
    mode: str,
    style: str = DEFAULT_STYLE,
    redact: bool,
    keep_last_turn: bool,
    since_clear: bool,
    title_override: str | None,
    out_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
    raw_doc = load_session(session_target, user_data_dir, since_clear=since_clear)
    strip_last = (session_target == "current") and not keep_last_turn
    clean_doc, redaction_report = sanitize_session(
        raw_doc,
        mode=mode,
        redact=redact,
        strip_last_turn=strip_last,
        title_override=title_override,
    )
    render_bundle(clean_doc, out_dir, mode=mode, style=style)
    stats = summarize_session_stats(clean_doc)
    doc_meta = {
        "session_id": clean_doc.session_id,
        "provider": clean_doc.provider,
        "title": clean_doc.title,
    }
    return doc_meta, redaction_report.to_dict(), stats


def _build_sanitized_bundle(
    *,
    session_target: str,
    user_data_dir: str | None,
    source: str | None,
    config: dict[str, Any],
    mode: str,
    style: str = DEFAULT_STYLE,
    redact: bool,
    keep_last_turn: bool,
    since_clear: bool,
    title_override: str | None,
    out_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int], str]:
    src = (source or "auto").strip()
    if src == "local":
        doc_meta, rep, stats = _export_local_bundle(
            session_target=session_target,
            user_data_dir=user_data_dir,
            mode=mode,
            style=style,
            redact=redact,
            keep_last_turn=keep_last_turn,
            since_clear=since_clear,
            title_override=title_override,
            out_dir=out_dir,
        )
        return doc_meta, rep, stats, "local"

    if src != "auto":
        resolved = resolve_remote_source(config, src)
        if not resolved:
            raise KeyError(f"Remote source '{src}' is not configured in session-share.json.")
        resolved_key, source_cfg = resolved
        doc_meta, rep, stats = export_remote_bundle(
            source_cfg,
            session_target=session_target,
            mode=mode,
            style=style,
            redact=redact,
            keep_last_turn=keep_last_turn,
            since_clear=since_clear,
            title_override=title_override,
            out_dir=out_dir,
            scripts_dir=SCRIPTS_DIR,
        )
        return doc_meta, rep, stats, resolved_key

    # Auto mode: local first, then paired remoteSources
    try:
        doc_meta, rep, stats = _export_local_bundle(
            session_target=session_target,
            user_data_dir=user_data_dir,
            mode=mode,
            style=style,
            redact=redact,
            keep_last_turn=keep_last_turn,
            since_clear=since_clear,
            title_override=title_override,
            out_dir=out_dir,
        )
        return doc_meta, rep, stats, "local"
    except (KeyError, FileNotFoundError) as local_exc:
        if session_target == "current":
            raise

        exec_host = lookup_session_execution_host(session_target, user_data_dir)
        if exec_host:
            resolved = resolve_remote_source(config, exec_host)
            if resolved:
                resolved_key, source_cfg = resolved
                doc_meta, rep, stats = export_remote_bundle(
                    source_cfg,
                    session_target=session_target,
                    mode=mode,
                    style=style,
                    redact=redact,
                    keep_last_turn=keep_last_turn,
                    since_clear=since_clear,
                    title_override=title_override,
                    out_dir=out_dir,
                    scripts_dir=SCRIPTS_DIR,
                )
                return doc_meta, rep, stats, resolved_key
            raise KeyError(
                f"Session '{session_target}' belongs to remote host '{exec_host}', "
                "which is not configured under remoteSources in session-share.json."
            ) from local_exc

        remote_sources = config.get("remoteSources")
        if isinstance(remote_sources, dict):
            for r_key, r_cfg in remote_sources.items():
                if not isinstance(r_cfg, dict):
                    continue
                if out_dir.exists():
                    shutil.rmtree(out_dir)
                try:
                    doc_meta, rep, stats = export_remote_bundle(
                        r_cfg,
                        session_target=session_target,
                        mode=mode,
                        style=style,
                        redact=redact,
                        keep_last_turn=keep_last_turn,
                        since_clear=since_clear,
                        title_override=title_override,
                        out_dir=out_dir,
                        scripts_dir=SCRIPTS_DIR,
                    )
                    return doc_meta, rep, stats, str(r_key)
                except Exception as exc:
                    msg = str(exc)
                    if "not found" in msg.lower():
                        continue
                    raise
        raise local_exc


def _format_updated_iso(ms: Any) -> str:
    if not ms:
        return ""
    return (
        datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )


def _cmd_list(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    src = (getattr(args, "source", None) or "local").strip()
    if src not in ("local", "auto"):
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
                "sourceHost": resolved_key,
                "updatedIso": _format_updated_iso(r.get("updatedAt")),
            }
            for r in raw_rows
        ]
    else:
        items = list_sessions(
            args.user_data_dir,
            limit=args.limit,
            query=args.search,
            include_cli_fallback=not args.no_cli_fallback,
        )
        rows = [
            {
                "sessionId": s.session_id,
                "provider": s.provider,
                "title": s.title,
                "source": s.source,
                "sourceHost": "local",
                "messageCount": s.message_count,
                "updatedAt": s.updated_at,
                "updatedIso": _format_updated_iso(s.updated_at),
            }
            for s in items
        ]
    if args.json:
        print(json.dumps({"ok": True, "sessions": rows}, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("No sessions found.")
        return 0
    for r in rows:
        print(
            f"{r['sessionId'][:8]}  [{r['provider']:11}]  {r['updatedIso']:16}  "
            f"msgs={r['messageCount']:<4}  {r['title']}"
        )
    return 0


def _cmd_preview(args: argparse.Namespace) -> int:
    cfg = _load_config(Path(args.config))
    mode = args.mode or str(cfg.get("defaultMode") or "clean")
    style = getattr(args, "style", None) or str(cfg.get("defaultStyle") or DEFAULT_STYLE)
    slug = generate_slug() if not args.slug else validate_slug(args.slug)
    out_dir = Path(args.out).expanduser().resolve() if args.out else (DEFAULT_PREVIEW_DIR / slug)
    if out_dir.exists():
        shutil.rmtree(out_dir)

    doc_meta, report_dict, stats, source_host = _build_sanitized_bundle(
        session_target=args.session,
        user_data_dir=args.user_data_dir,
        source=getattr(args, "source", None),
        config=cfg,
        mode=mode,
        style=style,
        redact=not args.no_redact,
        keep_last_turn=args.keep_last_turn,
        since_clear=args.since_clear,
        title_override=args.title,
        out_dir=out_dir,
    )
    index_path = out_dir / "index.html"
    payload = {
        "ok": True,
        "action": "preview",
        "sessionId": doc_meta["session_id"],
        "provider": doc_meta["provider"],
        "title": doc_meta["title"],
        "sourceHost": source_host,
        "mode": mode,
        "style": style,
        "slug": slug,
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

    with tempfile.TemporaryDirectory(prefix="orca-share-") as tmp_dir:
        bundle_dir = Path(tmp_dir) / slug
        doc_meta, report_dict, stats, source_host = _build_sanitized_bundle(
            session_target=args.session,
            user_data_dir=args.user_data_dir,
            source=getattr(args, "source", None),
            config=cfg,
            mode=mode,
            style=style,
            redact=not args.no_redact,
            keep_last_turn=args.keep_last_turn,
            since_clear=args.since_clear,
            title_override=args.title,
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
        "provider": doc_meta["provider"],
        "title": doc_meta["title"],
        "sourceHost": source_host,
        "mode": mode,
        "style": style,
        "publisher": publisher_name,
        "url": pub_res.get("url"),
        "status": "active",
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Share Orca sessions as self-contained static HTML.")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to session-share.json")
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER_PATH), help="Path to session-share-ledger.json")
    p.add_argument("--user-data-dir", default=None, help="Override Orca userData directory")

    sub = p.add_subparsers(dest="command", required=True)

    sp_list = sub.add_parser("list", help="List recent Orca sessions")
    sp_list.add_argument("--limit", type=int, default=20)
    sp_list.add_argument("--search", default=None)
    sp_list.add_argument("--source", default="local", help="'local' or remoteSources key/name")
    sp_list.add_argument("--no-cli-fallback", action="store_true")
    sp_list.add_argument("--json", action="store_true")
    sp_list.set_defaults(func=_cmd_list)

    def _add_export_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--session", default="current", help="'current' or session ID / prefix")
        sp.add_argument("--source", default=None, help="'auto', 'local', or remoteSources key/name")
        sp.add_argument("--mode", choices=VALID_MODES, default=None, help="Export detail level")
        sp.add_argument("--style", choices=VALID_STYLES, default=None, help="Page visual skin ('pixel' default, or 'mira')")
        sp.add_argument("--title", default=None, help="Override page title")
        sp.add_argument("--keep-last-turn", action="store_true", help="Keep trailing user trigger turn")
        sp.add_argument("--since-clear", action="store_true", help="Only include items after last context clear")
        sp.add_argument("--no-redact", action="store_true", help="Disable secret and home-path scrubbing")
        sp.add_argument("--slug", default=None, help="Explicit random slug")
        sp.add_argument("--json", action="store_true")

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
    sp_upd.add_argument("--mode", choices=VALID_MODES, default=None)
    sp_upd.add_argument("--style", choices=VALID_STYLES, default=None)
    sp_upd.add_argument("--title", default=None)
    sp_upd.add_argument("--publisher", default=None)
    sp_upd.add_argument("--keep-last-turn", action="store_true")
    sp_upd.add_argument("--since-clear", action="store_true")
    sp_upd.add_argument("--no-redact", action="store_true")
    sp_upd.add_argument("--json", action="store_true")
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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
