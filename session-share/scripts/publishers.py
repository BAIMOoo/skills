"""Pluggable publishers for session-share bundles."""

from __future__ import annotations

import io
import json
import mimetypes
import os
import posixpath
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import tarfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{12,64}$")
SAFE_REMOTE_DIR_RE = re.compile(r"^/[A-Za-z0-9._/-]{2,200}$")
SITE_DIR_NAME = "_site"
ORCA_ARTIFACTS_CLI_MAX_BYTES = 800 * 1024


def generate_slug(length: int = 16) -> str:
    """Generate a high-entropy URL-safe directory slug."""
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
    return "".join(secrets.choice(alphabet) for _ in range(max(12, min(64, length))))


def validate_slug(slug: str) -> str:
    """Validate slug characters and length to prevent path traversal."""
    s = (slug or "").strip()
    if not SLUG_RE.match(s):
        raise ValueError(
            f"Invalid share slug '{slug}'. Must match {SLUG_RE.pattern}."
        )
    return s


def validate_remote_dir(remote_dir: str) -> str:
    """Validate remote POSIX root directory."""
    raw = (remote_dir or "").strip()
    if ".." in raw.split("/"):
        raise ValueError(f"Unsafe or invalid remoteDir: '{remote_dir}'")
    d = posixpath.normpath(raw)
    if d == "/" or not SAFE_REMOTE_DIR_RE.match(d) or ".." in d.split("/"):
        raise ValueError(f"Unsafe or invalid remoteDir: '{remote_dir}'")
    return d


def _is_link_or_junction(path: Path) -> bool:
    """Return True when path is a symlink or Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    isjunction = getattr(os.path, "isjunction", None)
    if callable(isjunction):
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if reparse and (attrs & reparse):
            return True
    except OSError:
        pass
    return False


def build_bundle_tar_gz(bundle_dir: Path) -> bytes:
    """Package a rendered share bundle into a deterministic gzipped tar archive."""
    root = bundle_dir.resolve()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for item in sorted(root.rglob("*")):
            if item.is_symlink():
                continue
            rel = item.relative_to(root).as_posix()
            if not rel or rel.startswith(".") or ".." in rel.split("/"):
                continue
            info = tarfile.TarInfo(name=rel)
            if item.is_dir():
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            elif item.is_file():
                data = item.read_bytes()
                info.type = tarfile.REGTYPE
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class LocalPreviewPublisher:
    """Write share bundle into a local preview folder without uploading."""

    name = "local-preview"

    def __init__(self, preview_root: str | Path) -> None:
        self.preview_root = Path(preview_root).expanduser().resolve()

    def publish(self, bundle_dir: Path, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        dest = (self.preview_root / clean_slug).resolve()
        if dest.parent != self.preview_root:
            raise ValueError("Resolved preview target escaped preview root.")
        if dest.exists():
            shutil.rmtree(dest)
        self.preview_root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bundle_dir, dest)
        index_url = (dest / "index.html").as_uri()
        return {
            "publisher": self.name,
            "slug": clean_slug,
            "url": index_url,
            "localPath": str(dest),
            "warnings": [],
        }

    def revoke(self, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        dest = (self.preview_root / clean_slug).resolve()
        existed = dest.exists() and dest.parent == self.preview_root
        if existed:
            shutil.rmtree(dest)
        return {"publisher": self.name, "slug": clean_slug, "removed": existed}

    def publish_site(self, bundle_dir: Path) -> dict[str, Any]:
        dest = self.preview_root / SITE_DIR_NAME
        if dest.parent != self.preview_root or dest.name != SITE_DIR_NAME:
            raise ValueError("Resolved site target escaped preview root.")
        if _is_link_or_junction(dest):
            raise ValueError(f"Refusing to publish site into symlink or junction: {dest}")
        if dest.exists() and not dest.is_dir():
            raise ValueError(f"Refusing to overwrite non-directory site target: {dest}")
        if dest.exists() and dest.resolve().parent != self.preview_root:
            raise ValueError("Resolved site target escaped preview root.")
        self.preview_root.mkdir(parents=True, exist_ok=True)
        tmp = self.preview_root / f".{SITE_DIR_NAME}.tmp.{secrets.token_hex(4)}"
        old = self.preview_root / f".{SITE_DIR_NAME}.old.{secrets.token_hex(4)}"
        shutil.copytree(bundle_dir, tmp)
        moved_old = False
        installed = False
        try:
            if _is_link_or_junction(dest):
                raise ValueError(f"Refusing to publish site into symlink or junction: {dest}")
            if dest.exists():
                dest.rename(old)
                moved_old = True
            tmp.rename(dest)
            installed = True
        except Exception as exc:
            if moved_old and not dest.exists() and old.exists():
                try:
                    old.rename(dest)
                    moved_old = False
                except Exception as rb_exc:
                    raise RuntimeError(
                        f"Site publish failed ({exc}) and rollback failed ({rb_exc}); previous site preserved at {old}"
                    ) from exc
            raise
        finally:
            if tmp.exists():
                shutil.rmtree(tmp, ignore_errors=True)
            if installed and old.exists():
                shutil.rmtree(old, ignore_errors=True)
        return {
            "publisher": self.name,
            "siteDir": SITE_DIR_NAME,
            "url": (dest / "index.html").as_uri(),
            "localPath": str(dest),
            "warnings": [],
        }


class SshStaticPublisher:
    """Publish static share bundles to a remote host via SSH + tar.gz stream."""

    name = "ssh-static"

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.host = str(cfg.get("host") or "").strip()
        self.user = str(cfg.get("user") or "").strip()
        self.port = int(cfg.get("port") or 22)
        self.identity_file = str(cfg.get("identityFile") or "").strip()
        self.remote_dir = validate_remote_dir(str(cfg.get("remoteDir") or ""))
        self.base_url = str(cfg.get("baseUrl") or "").strip().rstrip("/")
        if not self.host or not self.user or not self.base_url:
            raise ValueError("ssh-static config requires host, user, remoteDir, and baseUrl.")

    def _ssh_base_args(self) -> list[str]:
        args = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectTimeout=15",
            "-p",
            str(self.port),
        ]
        if self.identity_file:
            key_path = str(Path(self.identity_file).expanduser())
            args.extend(["-i", key_path])
        args.append(f"{self.user}@{self.host}")
        return args

    def publish(self, bundle_dir: Path, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        archive = build_bundle_tar_gz(bundle_dir)
        q_root = shlex.quote(self.remote_dir)
        q_slug = shlex.quote(clean_slug)
        remote_script = (
            "set -euo pipefail; "
            f"ROOT={q_root}; SLUG={q_slug}; "
            'TMP="${ROOT}/.${SLUG}.tmp.$$"; '
            'OLD="${ROOT}/.${SLUG}.old.$$"; '
            'DEST="${ROOT}/${SLUG}"; '
            'rm -rf -- "$TMP" "$OLD"; '
            'mkdir -p -- "$TMP"; '
            'tar -xzf - -C "$TMP"; '
            'chmod -R u+rwX,go+rX,go-w -- "$TMP"; '
            'if [ -d "$DEST" ]; then mv -- "$DEST" "$OLD"; fi; '
            'mv -- "$TMP" "$DEST"; '
            'rm -rf -- "$OLD"'
        )
        cmd = [*self._ssh_base_args(), remote_script]
        proc = subprocess.run(
            cmd,
            input=archive,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH publish failed (exit {proc.returncode}): {err}")
        return {
            "publisher": self.name,
            "slug": clean_slug,
            "url": f"{self.base_url}/{clean_slug}/",
            "remotePath": f"{self.remote_dir}/{clean_slug}",
            "archiveBytes": len(archive),
            "warnings": [],
        }

    def revoke(self, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        target = posixpath.join(self.remote_dir, clean_slug)
        q_target = shlex.quote(target)
        remote_script = (
            "set -euo pipefail; "
            f"TARGET={q_target}; "
            'if [ -e "$TARGET" ]; then rm -rf -- "$TARGET"; echo REMOVED; else echo MISSING; fi'
        )
        cmd = [*self._ssh_base_args(), remote_script]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"SSH revoke failed (exit {proc.returncode}): {proc.stderr.strip()}")
        return {
            "publisher": self.name,
            "slug": clean_slug,
            "removed": "REMOVED" in (proc.stdout or ""),
            "remotePath": target,
        }

    def publish_site(self, bundle_dir: Path) -> dict[str, Any]:
        archive = build_bundle_tar_gz(bundle_dir)
        q_root = shlex.quote(self.remote_dir)
        remote_script = (
            "set -euo pipefail; "
            f"ROOT={q_root}; "
            'LOCK="${ROOT}/._site.lock"; '
            'LINK_TMP="${ROOT}/._site.link.$$"; '
            'OLD="${ROOT}/._site.old.$$"; '
            'DEST="${ROOT}/_site"; '
            'REL_DIR=""; '
            'INSTALLED=0; '
            'if ! mkdir -- "$LOCK" 2>/dev/null; then echo "Another _site deploy is in progress ($LOCK)" >&2; exit 1; fi; '
            'trap \'rm -rf -- "$LINK_TMP" "$LOCK"; if [ "$INSTALLED" -ne 1 ] && [ -n "$REL_DIR" ]; then rm -rf -- "$REL_DIR"; fi\' EXIT; '
            'REL_DIR="$(mktemp -d "${ROOT}/._site_rel.XXXXXXXXXX")"; '
            'REL_NAME="$(basename -- "$REL_DIR")"; '
            'tar -xzf - -C "$REL_DIR"; '
            'chmod -R u+rwX,go+rX,go-w -- "$REL_DIR"; '
            'rm -f -- "$LINK_TMP"; '
            'ln -s -- "$REL_NAME" "$LINK_TMP"; '
            'if [ -L "$DEST" ]; then '
            '  PREV_REL="$(readlink -- "$DEST" || true)"; '
            '  mv -Tf -- "$LINK_TMP" "$DEST"; '
            '  INSTALLED=1; '
            '  case "$PREV_REL" in '
            '    ._site_rel.*) '
            '      case "$PREV_REL" in '
            '        */*|*..*) ;; '
            '        *) if [ "$PREV_REL" != "$REL_NAME" ] && [ -d "${ROOT}/${PREV_REL}" ]; then rm -rf -- "${ROOT}/${PREV_REL}"; fi ;; '
            '      esac ;; '
            '  esac; '
            'elif [ -d "$DEST" ]; then '
            '  rm -rf -- "$OLD"; '
            '  mv -- "$DEST" "$OLD"; '
            '  if ! mv -Tf -- "$LINK_TMP" "$DEST"; then '
            '    if mv -- "$OLD" "$DEST"; then '
            '      echo "Atomic _site swap failed; restored previous _site" >&2; '
            '    else '
            '      echo "ROLLBACK FAILED; backup preserved at ${OLD}" >&2; '
            '    fi; '
            '    exit 1; '
            '  fi; '
            '  INSTALLED=1; '
            '  rm -rf -- "$OLD"; '
            'elif [ -e "$DEST" ]; then '
            '  echo "Refusing to overwrite non-directory target $DEST" >&2; '
            '  exit 1; '
            'else '
            '  mv -Tf -- "$LINK_TMP" "$DEST"; '
            '  INSTALLED=1; '
            'fi'
        )
        cmd = [*self._ssh_base_args(), remote_script]
        proc = subprocess.run(
            cmd,
            input=archive,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"SSH site publish failed (exit {proc.returncode}): {err}")
        return {
            "publisher": self.name,
            "siteDir": SITE_DIR_NAME,
            "url": f"{self.base_url}/",
            "remotePath": f"{self.remote_dir}/{SITE_DIR_NAME}",
            "archiveBytes": len(archive),
            "warnings": [],
        }


class OrcaArtifactsPublisher:
    """Optional publisher backed by `orca artifacts share` (for official Orca Cloud users)."""

    name = "orca-artifacts"

    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        self.cfg = cfg or {}

    def publish(self, bundle_dir: Path, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        index_file = bundle_dir / "index.html"
        size = index_file.stat().st_size
        if size > ORCA_ARTIFACTS_CLI_MAX_BYTES:
            raise RuntimeError(
                f"index.html is {size} bytes, exceeding Orca Artifacts CLI limit ({ORCA_ARTIFACTS_CLI_MAX_BYTES} bytes). "
                "Use `clean` mode or switch to ssh-static / http-upload."
            )
        warnings: list[str] = []
        if (bundle_dir / "assets").exists() or (bundle_dir / "visuals").exists():
            warnings.append(
                "orca artifacts share only uploads single-file index.html; local ./assets and ./visuals files are not uploaded."
            )

        cli = os.environ.get("ORCA_CLI_COMMAND", "").strip() or "orca"
        proc = subprocess.run(
            [shutil.which(cli) or cli, "artifacts", "share", str(index_file), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        try:
            payload = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            payload = {}
        if proc.returncode != 0 or not payload.get("ok"):
            err = payload.get("error") or proc.stderr or proc.stdout
            raise RuntimeError(f"orca artifacts share failed: {err}")

        res = payload.get("result") or {}
        url = str(res.get("shareUrl") or ((res.get("item") or {}).get("shareUrl")) or "")
        art_slug = str((((res.get("item") or {}).get("artifact") or {}).get("slug")) or res.get("slug") or clean_slug)
        return {
            "publisher": self.name,
            "slug": art_slug,
            "url": url,
            "artifactFile": str(index_file),
            "warnings": warnings,
        }

    def revoke(self, slug: str) -> dict[str, Any]:
        cli = os.environ.get("ORCA_CLI_COMMAND", "").strip() or "orca"
        proc = subprocess.run(
            [shutil.which(cli) or cli, "artifacts", "delete", slug, "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        return {
            "publisher": self.name,
            "slug": slug,
            "removed": proc.returncode == 0,
            "raw": (proc.stdout or proc.stderr).strip(),
        }

    def publish_site(self, bundle_dir: Path) -> dict[str, Any]:
        raise NotImplementedError(
            "orca-artifacts only supports single-file artifact shares; use ssh-static or local-preview for publish-home."
        )


class HttpUploadPublisher:
    """Generic HTTP PUT/DELETE publisher (for Cloudflare Worker or custom endpoints)."""

    name = "http-upload"

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.upload_url = str(cfg.get("uploadUrl") or "").strip().rstrip("/")
        self.base_url = str(cfg.get("baseUrl") or "").strip().rstrip("/")
        self.token_env = str(cfg.get("tokenEnvVar") or "ORCA_SHARE_UPLOAD_TOKEN").strip()
        if not self.upload_url or not self.base_url:
            raise ValueError("http-upload config requires uploadUrl and baseUrl.")

    def _auth_header(self) -> dict[str, str]:
        token = os.environ.get(self.token_env, "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def publish(self, bundle_dir: Path, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        root = bundle_dir.resolve()
        headers = self._auth_header()
        uploaded = 0
        for item in sorted(root.rglob("*")):
            if not item.is_file() or item.is_symlink():
                continue
            rel = item.relative_to(root).as_posix()
            url = f"{self.upload_url}/{clean_slug}/{rel}"
            ctype, _ = mimetypes.guess_type(item.name)
            req = urllib.request.Request(
                url,
                data=item.read_bytes(),
                method="PUT",
                headers={**headers, "Content-Type": ctype or "application/octet-stream"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status >= 300:
                    raise RuntimeError(f"HTTP PUT {url} returned {resp.status}")
            uploaded += 1
        return {
            "publisher": self.name,
            "slug": clean_slug,
            "url": f"{self.base_url}/{clean_slug}/",
            "uploadedFiles": uploaded,
            "warnings": [],
        }

    def revoke(self, slug: str) -> dict[str, Any]:
        clean_slug = validate_slug(slug)
        url = f"{self.upload_url}/{clean_slug}/"
        req = urllib.request.Request(url, method="DELETE", headers=self._auth_header())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return {"publisher": self.name, "slug": clean_slug, "removed": resp.status < 300}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"publisher": self.name, "slug": clean_slug, "removed": False}
            raise

    def publish_site(self, bundle_dir: Path) -> dict[str, Any]:
        raise NotImplementedError(
            "http-upload cannot perform atomic multi-file _site/ swaps; use ssh-static or local-preview for publish-home."
        )


def create_publisher(name: str, config: dict[str, Any], default_preview_dir: Path) -> Any:
    """Factory returning the requested publisher instance."""
    publishers_cfg = config.get("publishers") or {}
    if name == "local-preview":
        p_cfg = publishers_cfg.get("local-preview") or {}
        root = p_cfg.get("dir") or default_preview_dir
        return LocalPreviewPublisher(root)
    if name == "ssh-static":
        return SshStaticPublisher(publishers_cfg.get("ssh-static") or {})
    if name == "orca-artifacts":
        return OrcaArtifactsPublisher(publishers_cfg.get("orca-artifacts") or {})
    if name == "http-upload":
        return HttpUploadPublisher(publishers_cfg.get("http-upload") or {})
    raise ValueError(
        f"Unknown publisher '{name}'. Supported: local-preview, ssh-static, orca-artifacts, http-upload."
    )
