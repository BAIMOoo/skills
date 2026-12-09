"""Zero-install SSH remote-source reader and exporter for paired Orca hosts."""

from __future__ import annotations

import io
import json
import os
import posixpath
import shlex
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

META_FILENAME = "__orca_share_meta.json"
MODULE_NAMES = (
    "models.py",
    "orca_reader.py",
    "sanitizer.py",
    "pixel_fonts.py",
    "renderer.py",
    "turn_range.py",
)
ERROR_MARKER = "ORCA_SHARE_ERROR "

_REMOTE_BOOTSTRAP = "\n".join(
    [
        "import io, json, os, sys, tarfile, tempfile",
        "from datetime import timedelta, timezone",
        "from pathlib import Path",
        "def emit_json(obj):",
        "    sys.stdout.buffer.write(json.dumps(obj, ensure_ascii=False).encode('utf-8'))",
        "def run(req, tmp_path):",
        "    for name, src in req['modules'].items():",
        "        (tmp_path / name).write_text(src, encoding='utf-8')",
        "    sys.path.insert(0, str(tmp_path))",
        "    import orca_reader, sanitizer, renderer, turn_range",
        "    if req.get('tzOffsetMinutes') is not None:",
        "        turn_range.LOCAL_TZ = timezone(timedelta(minutes=int(req['tzOffsetMinutes'])))",
        "    udir = req.get('userDataDir') or None",
        "    if udir:",
        "        udir = os.path.expanduser(udir)",
        "    if req['action'] == 'list':",
        "        items = orca_reader.list_sessions(",
        "            udir,",
        "            limit=int(req.get('limit') or 20),",
        "            query=req.get('query'),",
        "            include_cli_fallback=bool(req.get('includeCliFallback', True)),",
        "        )",
        "        rows = [",
        "            {",
        "                'sessionId': s.session_id,",
        "                'provider': s.provider,",
        "                'title': s.title,",
        "                'source': s.source,",
        "                'messageCount': s.message_count,",
        "                'updatedAt': s.updated_at,",
        "            }",
        "            for s in items",
        "        ]",
        "        emit_json(rows)",
        "        return",
        "    if req['action'] not in ('turns', 'export'):",
        "        raise ValueError('Unknown remote action: ' + str(req['action']))",
        "    raw_doc = orca_reader.load_session(",
        "        req['sessionTarget'],",
        "        udir,",
        "        since_clear=bool(req.get('sinceClear', False)),",
        "    )",
        "    if req['action'] == 'turns':",
        "        clean_doc, _ = sanitizer.sanitize_session(",
        "            raw_doc, mode='clean', redact=True,",
        "            strip_last_turn=bool(req.get('stripLastTurn', False)),",
        "        )",
        "        turns = turn_range.build_turns(clean_doc)",
        "        out = {",
        "            'sessionId': clean_doc.session_id,",
        "            'host': clean_doc.host,",
        "            'provider': clean_doc.provider,",
        "            'title': clean_doc.title,",
        "            'turnCount': len(turns),",
        "        }",
        "        if req.get('search'):",
        "            out['matches'] = turn_range.find_turns(turns, req['search'])",
        "        else:",
        "            out['turns'] = [turn_range.turn_row(t) for t in turns]",
        "        emit_json(out)",
        "        return",
        "    clean_doc, report = sanitizer.sanitize_session(",
        "        raw_doc,",
        "        mode=req['mode'],",
        "        redact=bool(req.get('redact', True)),",
        "        strip_last_turn=bool(req.get('stripLastTurn', False)),",
        "        title_override=req.get('titleOverride'),",
        "    )",
        "    clean_doc, range_info = turn_range.slice_session(clean_doc, req.get('rangeSpec'))",
        "    bundle_dir = tmp_path / 'bundle'",
        "    renderer.render_bundle(clean_doc, bundle_dir, mode=req['mode'], style=req.get('style') or getattr(renderer, 'DEFAULT_STYLE', 'mira'))",
        "    meta = {",
        "        'sessionId': clean_doc.session_id,",
        "        'host': clean_doc.host,",
        "        'provider': clean_doc.provider,",
        "        'title': clean_doc.title,",
        "        'range': range_info['summary'],",
        "        'rangeSpec': range_info['spec'],",
        "        'stats': sanitizer.summarize_session_stats(clean_doc),",
        "        'redaction': report.to_dict(),",
        "    }",
        "    (bundle_dir / '__orca_share_meta.json').write_text(",
        "        json.dumps(meta, ensure_ascii=False), encoding='utf-8'",
        "    )",
        "    buf = io.BytesIO()",
        "    with tarfile.open(fileobj=buf, mode='w:gz') as tf:",
        "        for item in sorted(bundle_dir.rglob('*')):",
        "            if item.is_symlink():",
        "                continue",
        "            rel = item.relative_to(bundle_dir).as_posix()",
        "            if not rel or rel.startswith('.') or '..' in rel.split('/'):",
        "                continue",
        "            info = tarfile.TarInfo(name=rel)",
        "            if item.is_dir():",
        "                info.type = tarfile.DIRTYPE",
        "                info.mode = 0o755",
        "                tf.addfile(info)",
        "            elif item.is_file():",
        "                data = item.read_bytes()",
        "                info.type = tarfile.REGTYPE",
        "                info.size = len(data)",
        "                info.mode = 0o644",
        "                tf.addfile(info, io.BytesIO(data))",
        "    sys.stdout.buffer.write(buf.getvalue())",
        "req = json.loads(sys.stdin.buffer.read().decode('utf-8'))",
        "try:",
        "    with tempfile.TemporaryDirectory(prefix='orca-share-remote-') as tmp:",
        "        run(req, Path(tmp))",
        "except Exception as exc:",
        "    err = {'error': str(exc), 'payload': getattr(exc, 'payload', None)}",
        "    sys.stderr.buffer.write(('\\n" + ERROR_MARKER + "' + json.dumps(err, ensure_ascii=False, default=str) + '\\n').encode('utf-8'))",
        "    sys.exit(3)",
    ]
)


class RemoteSourceError(RuntimeError):
    """A remote export or listing failed; `payload` carries structured details when known."""

    def __init__(self, message: str, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.payload = payload


def _remote_failure(returncode: int, stderr_text: str) -> RemoteSourceError:
    """Turn the bootstrap's marked error line into a readable exception."""
    for line in reversed(stderr_text.splitlines()):
        if line.startswith(ERROR_MARKER):
            try:
                err = json.loads(line[len(ERROR_MARKER) :])
            except json.JSONDecodeError:
                break
            payload = err.get("payload") if isinstance(err.get("payload"), dict) else None
            return RemoteSourceError(f"Remote host: {err.get('error')}", payload)
    return RemoteSourceError(f"Remote source command failed (exit {returncode}): {stderr_text.strip()}")


def _local_tz_offset_minutes() -> int:
    offset = datetime.now().astimezone().utcoffset()
    return int(offset.total_seconds() // 60) if offset else 0


def resolve_remote_source(
    config: dict[str, Any],
    source_key: str,
) -> tuple[str, dict[str, Any]] | None:
    """Resolve a remoteSources entry by exact ID, runtime prefix, or name."""
    sources = config.get("remoteSources")
    if not isinstance(sources, dict) or not source_key:
        return None
    needle = source_key.strip()
    if needle in sources and isinstance(sources[needle], dict):
        return needle, sources[needle]
    if f"runtime:{needle}" in sources and isinstance(sources[f"runtime:{needle}"], dict):
        return f"runtime:{needle}", sources[f"runtime:{needle}"]

    low = needle.lower()
    for key, val in sources.items():
        if not isinstance(val, dict):
            continue
        name = str(val.get("name") or "").strip().lower()
        if name and name == low:
            return str(key), val
    for key, val in sources.items():
        if isinstance(val, dict) and str(key).lower().startswith(low):
            return str(key), val
    return None


def safe_extract_tar_gz(archive_bytes: bytes, dest_dir: Path) -> None:
    """Extract a tar.gz stream while rejecting symlinks, hardlinks, and path traversal."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            raw_name = member.name
            if not raw_name or raw_name.startswith(("/", "\\")) or "\\" in raw_name:
                raise ValueError(f"Unsafe tar member path: '{raw_name}'")
            if member.issym() or member.islnk() or not (member.isdir() or member.isfile()):
                raise ValueError(f"Disallowed tar member type for '{raw_name}'")

            posix_parts = PurePosixPath(raw_name).parts
            if not posix_parts or ".." in posix_parts or ":" in posix_parts[0]:
                raise ValueError(f"Path traversal or drive letter in tar member: '{raw_name}'")
            clean_rel = posixpath.normpath(raw_name)
            if clean_rel in (".", "") or clean_rel.startswith(".."):
                continue

            target = (dest_root / Path(*PurePosixPath(clean_rel).parts)).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(f"Tar member escaped destination directory: '{raw_name}'") from exc

            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise ValueError(f"Failed to read file bytes from tar member: '{raw_name}'")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(extracted.read())


def _load_local_modules(scripts_dir: Path) -> dict[str, str]:
    modules: dict[str, str] = {}
    for mod in MODULE_NAMES:
        modules[mod] = (scripts_dir / mod).read_text(encoding="utf-8")
    return modules


def _build_ssh_cmd(source_cfg: dict[str, Any]) -> list[str]:
    host = str(source_cfg.get("sshHost") or "").strip()
    user = str(source_cfg.get("sshUser") or "").strip()
    port = int(source_cfg.get("sshPort") or 22)
    identity_file = str(source_cfg.get("identityFile") or "").strip()
    py_bin = str(source_cfg.get("python") or "python3").strip()
    if not host or not user:
        raise ValueError("remoteSources entry requires sshHost and sshUser.")

    args = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "ConnectTimeout=15",
        "-p",
        str(port),
    ]
    if identity_file:
        args.extend(["-i", str(Path(identity_file).expanduser())])
    args.append(f"{user}@{host}")
    args.append(f"{shlex.quote(py_bin)} -c {shlex.quote(_REMOTE_BOOTSTRAP)}")
    return args


def _run_remote_runner(
    source_cfg: dict[str, Any],
    payload: dict[str, Any],
    *,
    timeout_s: float = 60.0,
) -> bytes:
    custom_runner = source_cfg.get("_runner")
    stdin_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if callable(custom_runner):
        return bytes(custom_runner(_REMOTE_BOOTSTRAP, stdin_bytes))

    cmd = _build_ssh_cmd(source_cfg)
    proc = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise _remote_failure(proc.returncode, proc.stderr.decode("utf-8", errors="replace"))
    return proc.stdout


def export_remote_bundle(
    source_cfg: dict[str, Any],
    *,
    session_target: str,
    mode: str,
    style: str = "mira",
    redact: bool,
    keep_last_turn: bool = False,
    strip_last_turn: bool | None = None,
    since_clear: bool,
    title_override: str | None,
    range_spec: dict[str, Any] | None = None,
    out_dir: Path,
    scripts_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int]]:
    """Export, sanitize, slice, and render a session on a paired remote host via SSH."""
    if strip_last_turn is None:
        strip_last_turn = (session_target == "current") and not keep_last_turn
    payload = {
        "action": "export",
        "modules": _load_local_modules(scripts_dir),
        "userDataDir": source_cfg.get("userDataDir") or None,
        "sessionTarget": session_target,
        "mode": mode,
        "style": style,
        "redact": redact,
        "stripLastTurn": strip_last_turn,
        "sinceClear": since_clear,
        "titleOverride": title_override,
        "rangeSpec": range_spec,
        "tzOffsetMinutes": _local_tz_offset_minutes(),
    }
    archive_bytes = _run_remote_runner(source_cfg, payload, timeout_s=90.0)
    safe_extract_tar_gz(archive_bytes, out_dir)

    meta_file = out_dir / META_FILENAME
    if not meta_file.is_file():
        raise RuntimeError(f"Remote bundle missing {META_FILENAME}")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    meta_file.unlink()

    doc_meta = {
        "session_id": str(meta.get("sessionId") or session_target),
        "provider": str(meta.get("provider") or "unknown"),
        "title": str(meta.get("title") or ""),
        "host": str(meta.get("host") or "orca"),
        "range": meta.get("range"),
        "rangeSpec": meta.get("rangeSpec"),
    }
    redaction_dict = dict(meta.get("redaction") or {})
    stats_dict = dict(meta.get("stats") or {})
    return doc_meta, redaction_dict, stats_dict


def list_remote_turns(
    source_cfg: dict[str, Any],
    *,
    session_target: str,
    strip_last_turn: bool,
    since_clear: bool,
    search: str | None,
    scripts_dir: Path,
) -> dict[str, Any]:
    """List (or search) the question/answer turns of a session on a paired remote host."""
    payload = {
        "action": "turns",
        "modules": _load_local_modules(scripts_dir),
        "userDataDir": source_cfg.get("userDataDir") or None,
        "sessionTarget": session_target,
        "stripLastTurn": strip_last_turn,
        "sinceClear": since_clear,
        "search": search,
        "tzOffsetMinutes": _local_tz_offset_minutes(),
    }
    out_bytes = _run_remote_runner(source_cfg, payload, timeout_s=60.0)
    result = json.loads(out_bytes.decode("utf-8"))
    if not isinstance(result, dict):
        raise RuntimeError("Invalid turn list returned by remote host.")
    return result


def list_remote_sessions(
    source_cfg: dict[str, Any],
    *,
    limit: int,
    query: str | None,
    include_cli_fallback: bool,
    scripts_dir: Path,
) -> list[dict[str, Any]]:
    """List Orca sessions on a paired remote host via SSH."""
    payload = {
        "action": "list",
        "modules": _load_local_modules(scripts_dir),
        "userDataDir": source_cfg.get("userDataDir") or None,
        "limit": limit,
        "query": query,
        "includeCliFallback": include_cli_fallback,
    }
    out_bytes = _run_remote_runner(source_cfg, payload, timeout_s=45.0)
    rows = json.loads(out_bytes.decode("utf-8"))
    if not isinstance(rows, list):
        raise RuntimeError("Invalid session list returned by remote host.")
    return rows
