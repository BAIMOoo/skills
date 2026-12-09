"""Unit tests for the standalone homepage renderer, CLI commands, and _site/ publisher isolation."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import home_renderer  # noqa: E402
import models  # noqa: E402
import publishers  # noqa: E402
import renderer  # noqa: E402
import share_session  # noqa: E402


class TestHomepageRenderer(unittest.TestCase):
    def test_bundle_integrity_security_and_hygiene(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "_site"
            cfg = home_renderer.HomepageConfig(
                site_title='Orca <script>alert("xss")</script>',
                default_style="mira",
                repo_url="https://github.com/BAIMOoo/skills",
                featured=[
                    home_renderer.FeaturedDemo(
                        title='Demo <b>"Quoted"</b>',
                        url="/DemoSlug123456/",
                        summary="Safe <img src=x onerror=alert(1)> summary",
                        meta="Orca · 纯净阅读 · 4 轮对话",
                        slug="DemoSlug123456",
                    )
                ],
            )
            home_renderer.render_homepage_bundle(cfg, out_dir)

            index_file = out_dir / "index.html"
            css_file = out_dir / "styles.css"
            js_file = out_dir / "app.js"
            assets_dir = out_dir / "assets"

            self.assertTrue(index_file.is_file())
            self.assertTrue(css_file.is_file())
            self.assertTrue(js_file.is_file())
            self.assertTrue(assets_dir.is_dir())

            html_txt = index_file.read_text(encoding="utf-8")
            css_txt = css_file.read_text(encoding="utf-8")
            js_txt = js_file.read_text(encoding="utf-8")

            # Robots noindex & strict HTML escaping
            self.assertIn('<meta name="robots" content="noindex, nofollow, noarchive" />', html_txt)
            self.assertNotIn('<script>alert("xss")</script>', html_txt)
            self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_txt)
            self.assertNotIn("<img src=x onerror=alert(1)>", html_txt)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_txt)
            self.assertIn('data-demo-link="true"', html_txt)
            self.assertIn('data-base-href="/DemoSlug123456/"', html_txt)

            # Zero external CDN dependencies
            for forbidden in (
                "fonts.googleapis.com",
                "fonts.gstatic.com",
                "cdn.jsdelivr.net",
                "unpkg.com",
                "cdnjs.cloudflare.com",
                "esm.sh",
            ):
                self.assertNotIn(forbidden, html_txt)
                self.assertNotIn(forbidden, css_txt)
                self.assertNotIn(forbidden, js_txt)
            self.assertIsNone(re.search(r'<script[^>]+src="https?://', html_txt, re.IGNORECASE))
            self.assertIsNone(re.search(r'<link[^>]+href="https?://', html_txt, re.IGNORECASE))

            # Design & copy hygiene checks
            self.assertNotIn("—", html_txt)
            self.assertNotIn(" – ", html_txt)
            self.assertNotIn("<br><em>", html_txt)
            self.assertNotIn("transition: all", css_txt)
            self.assertIn("prefers-reduced-motion", css_txt)
            self.assertIn("orca-share-theme", html_txt)
            self.assertIn("orca-share-theme", js_txt)
            self.assertNotIn("C:\\Users\\", html_txt)
            # B10 / B11 / B12 / B13 structural regressions & verbatim hero copy
            hero_h1, hero_sub = "把本地对话变成一页易于分享的网页", "支持orca与t3code整段或局部导出，自动脱敏"
            self.assertIn('<body id="top">', html_txt)
            self.assertEqual(re.sub(r"<[^>]+>", "", m.group(1)) if (m := re.search(r'<h1 id="hero-heading">(.*?)</h1>', html_txt)) else "", hero_h1)
            self.assertIn(f'<p class="hero-sub">{hero_sub}</p>', html_txt)
            if (assets_dir / "fusion-pixel-prop.woff2").is_file():
                from fontTools.ttLib import TTFont
                with TTFont(str(assets_dir / "fusion-pixel-prop.woff2")) as ft:
                    self.assertLessEqual(set(map(ord, hero_h1 + hero_sub)), set(ft.getBestCmap() or {}))
            self.assertNotIn("opacity: 0.62", css_txt)
            self.assertIn("overflow-wrap: anywhere", css_txt)

    def test_direct_render_boundary_rejects_unsafe_urls_n2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "_site"
            cfg = home_renderer.HomepageConfig(
                site_title="Boundary Test",
                repo_url="https://example.com:65536/repo",
                featured=[
                    home_renderer.FeaturedDemo(title="XSS", url="javascript:alert(1)"),
                    home_renderer.FeaturedDemo(title="EmptyHost", url="https://"),
                    home_renderer.FeaturedDemo(title="BadPortRange", url="https://example.com:65536/a"),
                    home_renderer.FeaturedDemo(title="BadPortZero", url="https://example.com:0/a"),
                    home_renderer.FeaturedDemo(title="BadPortAlpha", url="https://example.com:abc/a"),
                    home_renderer.FeaturedDemo(title="ProtoRel", url="//evil.example.com/a"),
                    home_renderer.FeaturedDemo(title="DotMultiSlash", url="/.//evil.example.com/a"),
                    home_renderer.FeaturedDemo(title="ParentMultiSlash", url="/a/..//evil.example.com/a"),
                    home_renderer.FeaturedDemo(title="Backslash", url="/\\evil.example.com/a"),
                ],
            )
            home_renderer.render_homepage_bundle(cfg, out_dir)
            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("javascript:alert(1)", html_txt)
            self.assertNotIn('href="https://"', html_txt)
            self.assertNotIn(":65536", html_txt)
            self.assertNotIn(":abc", html_txt)
            self.assertNotIn("evil.example.com", html_txt)
            self.assertIn(home_renderer.DEFAULT_REPO_URL, html_txt)
            self.assertIn("empty-demos", html_txt)

    def test_empty_featured_renders_local_config_guide(self) -> None:
        self.assertEqual(home_renderer.DEFAULT_SITE_TITLE, "Session Share")
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "_site"
            home_renderer.render_homepage_bundle(home_renderer.HomepageConfig(), out_dir)
            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("<title>Session Share</title>", html_txt)
            self.assertIn('<span class="brand-wordmark">Session Share</span>', html_txt)
            self.assertIn("npx skills add BAIMOoo/skills --skill session-share", html_txt)
            self.assertNotIn("--skill orca-session-share", html_txt)
            self.assertIn("<span>Session Share · 纯静态自托管会话分享</span>", html_txt)
            self.assertIn("empty-demos", html_txt)
            self.assertIn("featuredSlugs", html_txt)
            self.assertIn("ExampleSlug1234", html_txt)
            self.assertNotIn('data-demo-link="true"', html_txt)
            prop_woff2 = out_dir / "assets" / "fusion-pixel-prop.woff2"
            if prop_woff2.is_file():
                from fontTools.ttLib import TTFont
                with TTFont(str(prop_woff2)) as ft:
                    cmap = set(ft.getBestCmap() or {})
                    self.assertLessEqual(set(map(ord, "Session Share · 纯静态自托管会话分享")), cmap)

    def test_unsafe_urls_rejected(self) -> None:
        cfg = {
            "homepage": {
                "repoUrl": "https://",
                "featuredItems": [
                    {"title": "Bad JS", "url": "javascript:alert(1)"},
                    {"title": "Bad VBS", "url": "vbscript:msgbox(1)"},
                    {"title": "Bad Data", "url": "data:text/html,<script>1</script>"},
                    {"title": "Bad File", "url": "file:///etc/passwd"},
                    {"title": "Bad ProtoRel", "url": "//evil.example.com/pwn"},
                    {"title": "Bad EmptyHTTPS", "url": "https://"},
                    {"title": "Bad EmptyHTTP", "url": "http://"},
                    {"title": "Bad PortOnly", "url": "https://:443/path"},
                    {"title": "Bad Port65536", "url": "https://example.com:65536/x"},
                    {"title": "Bad Port0", "url": "https://example.com:0/x"},
                    {"title": "Bad PortAlpha", "url": "https://example.com:abc/x"},
                    {"title": "Bad PortPlus", "url": "https://example.com:+80/x"},
                    {"title": "Bad DotMultiSlash", "url": "/.//evil.example.com/x"},
                    {"title": "Bad ParentMultiSlash", "url": "/a/..//evil.example.com/x"},
                    {"title": "Bad Backslash", "url": "/\\evil.example.com/x"},
                    {"title": "Good Rel", "url": "/GoodSlug123456/?src=qa#top", "summary": "Valid"},
                    {"title": "Good HTTPS", "url": "https://share.example.com:8443/GoodSlug654321/"},
                ],
            }
        }
        resolved, warnings = home_renderer.resolve_homepage_data(cfg, {"version": 1, "shares": []})
        self.assertEqual(resolved.repo_url, home_renderer.DEFAULT_REPO_URL)
        self.assertEqual(
            [d.url for d in resolved.featured],
            ["/GoodSlug123456/?src=qa#top", "https://share.example.com:8443/GoodSlug654321/"],
        )
        self.assertGreaterEqual(len(warnings), 16)
        for bad_url in (
            "https://",
            "https://example.com:65536/x",
            "https://example.com:0/x",
            "https://example.com:abc/x",
            "/.//evil.example.com/x",
            "/a/..//evil.example.com/x",
        ):
            with self.assertRaises(ValueError, msg=f"Expected strict rejection for {bad_url}"):
                home_renderer.resolve_homepage_data(
                    {"homepage": {"featuredItems": [{"title": "Bad", "url": bad_url}]}},
                    {"version": 1, "shares": []},
                    strict=True,
                )
        for bad_repo in ("https://", "https://example.com:65536/repo", "https://example.com:abc/repo"):
            with self.assertRaises(ValueError, msg=f"Expected strict repoUrl rejection for {bad_repo}"):
                home_renderer.resolve_homepage_data(
                    {"homepage": {"repoUrl": bad_repo}},
                    {"version": 1, "shares": []},
                    strict=True,
                )

    def test_template_files_under_line_budget(self) -> None:
        for rel in (
            "home_template/index.html",
            "home_template/styles.css",
            "home_template/app.js",
            "home_renderer.py",
        ):
            lines = (SCRIPTS_DIR / rel).read_text(encoding="utf-8").splitlines()
            self.assertLess(len(lines), 700, f"{rel} has {len(lines)} lines (must be < 700)")


class TestHomepageCliAndIsolation(unittest.TestCase):
    def _write_fixture(self, td: Path) -> tuple[Path, Path, Path]:
        preview_root = td / "previews"
        cfg_path = td / "session-share.json"
        ledger_path = td / "session-share-ledger.json"

        cfg = {
            "defaultPublisher": "local-preview",
            "defaultStyle": "mira",
            "publishers": {"local-preview": {"dir": str(preview_root)}},
            "homepage": {
                "defaultStyle": "mira",
                "featuredSlugs": [
                    "ActivePublic1234",
                    {"slug": "LocalPreview1234", "summary": "Custom summary"},
                    "RevokedShare1234",
                    "MissingShare1234",
                ],
            },
        }
        ledger = {
            "version": 1,
            "shares": [
                {
                    "slug": "ActivePublic1234",
                    "title": "Public Active Session",
                    "host": "orca",
                    "mode": "clean",
                    "status": "active",
                    "url": "https://share.example.com/ActivePublic1234/",
                    "range": {"wholeSession": False, "count": 4, "total": 9},
                    "updatedAt": "2026-04-10T10:00:00+08:00",
                },
                {
                    "slug": "LocalPreview1234",
                    "title": "Local File URL Session",
                    "host": "t3",
                    "mode": "standard",
                    "status": "active",
                    "url": "file:///C:/Users/secret_user/previews/LocalPreview1234/index.html",
                    "stats": {"userTurns": 3},
                    "updatedAt": "2026-04-11T10:00:00+08:00",
                },
                {
                    "slug": "UnlistedSecret12",
                    "title": "Private Unlisted Share Must Never Appear",
                    "host": "orca",
                    "mode": "clean",
                    "status": "active",
                    "url": "https://share.example.com/UnlistedSecret12/",
                },
                {
                    "slug": "RevokedShare1234",
                    "title": "Revoked Share Must Never Appear",
                    "host": "orca",
                    "mode": "clean",
                    "status": "revoked",
                    "url": "https://share.example.com/RevokedShare1234/",
                },
            ],
        }
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg_path, ledger_path, preview_root

    def _run_cli(self, argv: list[str]) -> tuple[int, dict]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = share_session.main(argv)
        return code, json.loads(buf.getvalue())

    def test_preview_home_only_exposes_listed_active_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path, ledger_path, _ = self._write_fixture(root)
            out_dir = root / "preview-out"
            sentinel_dir = out_dir / "SentinelShare1234"
            sentinel_dir.mkdir(parents=True)
            sentinel_file = sentinel_dir / "index.html"
            sentinel_file.write_text("KEEP_SENTINEL", encoding="utf-8")

            code, payload = self._run_cli(
                [
                    "--config",
                    str(cfg_path),
                    "--ledger",
                    str(ledger_path),
                    "preview-home",
                    "--out",
                    str(out_dir),
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["action"], "preview-home")
            self.assertEqual(payload["featuredCount"], 2)
            self.assertEqual([d["slug"] for d in payload["featured"]], ["ActivePublic1234", "LocalPreview1234"])
            # B1: preview-home --out writes into <out>/_site/ and preserves sibling share directories
            site_dir = out_dir / "_site"
            self.assertEqual(Path(payload["previewDir"]), site_dir.resolve())
            self.assertEqual(sentinel_file.read_text(encoding="utf-8"), "KEEP_SENTINEL")
            # Local file:// URL must be normalized to root-relative path without leaking username
            self.assertEqual(payload["featured"][1]["url"], "/LocalPreview1234/")

            joined_warnings = "\n".join(payload["warnings"])
            self.assertIn("RevokedShare1234", joined_warnings)
            self.assertIn("MissingShare1234", joined_warnings)

            html_txt = (site_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("Public Active Session", html_txt)
            self.assertIn("/LocalPreview1234/", html_txt)
            self.assertNotIn("UnlistedSecret12", html_txt)
            self.assertNotIn("Private Unlisted Share Must Never Appear", html_txt)
            self.assertNotIn("RevokedShare1234", html_txt)
            self.assertNotIn("Revoked Share Must Never Appear", html_txt)
            self.assertNotIn("secret_user", html_txt)

            # --strict fails cleanly when a featuredSlug is revoked or missing
            strict_code, strict_payload = self._run_cli(
                [
                    "--config",
                    str(cfg_path),
                    "--ledger",
                    str(ledger_path),
                    "preview-home",
                    "--out",
                    str(root / "strict-out"),
                    "--strict",
                    "--json",
                ]
            )
            self.assertEqual(strict_code, 1)
            self.assertFalse(strict_payload["ok"])
            self.assertIn("RevokedShare1234", strict_payload["error"])

    def test_missing_cjk_pixel_font_cache_emits_actionable_warning_b7(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path, ledger_path, _ = self._write_fixture(root)
            missing_cache = root / "no-such-font-cache"
            with mock.patch.dict(os.environ, {"ORCA_SHARE_FONT_CACHE": str(missing_cache)}):
                code, payload = self._run_cli(
                    [
                        "--config",
                        str(cfg_path),
                        "--ledger",
                        str(ledger_path),
                        "preview-home",
                        "--out",
                        str(root / "preview-no-fonts"),
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            joined = "\n".join(payload["warnings"])
            self.assertIn("Fusion Pixel 12px", joined)
            self.assertIn("ORCA_SHARE_FONT_CACHE", joined)

    def test_local_publish_site_rejects_junction_or_symlink_and_preserves_backup_b2_b3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            preview_root = root / "previews"
            slug_dir = preview_root / "SentinelSlug1234"
            slug_dir.mkdir(parents=True)
            sentinel = slug_dir / "index.html"
            sentinel.write_text("ORIGINAL_SHARE", encoding="utf-8")

            bundle_dir = root / "bundle"
            home_renderer.render_homepage_bundle(home_renderer.HomepageConfig(), bundle_dir)

            # B2: Create NTFS junction on Windows (or symlink on POSIX) pointing _site -> SentinelSlug1234
            site_link = preview_root / "_site"
            if os.name == "nt":
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(site_link), str(slug_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            else:
                site_link.symlink_to(slug_dir, target_is_directory=True)

            pub = publishers.LocalPreviewPublisher(preview_root)
            with self.assertRaises(ValueError):
                pub.publish_site(bundle_dir)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "ORIGINAL_SHARE")

            # Remove junction/link and verify B3 rollback preserves backup if swap & rollback both fail
            if os.name == "nt":
                os.rmdir(site_link)
            else:
                site_link.unlink()

            pub.publish_site(bundle_dir)
            (site_link / "marker.txt").write_text("PREVIOUS_SITE", encoding="utf-8")

            real_rename = Path.rename
            calls = {"n": 0}

            def _failing_rename(self_p: Path, target: Path):
                calls["n"] += 1
                if calls["n"] == 1:
                    return real_rename(self_p, target)  # dest -> old succeeds
                raise OSError("simulated swap & rollback failure")

            with mock.patch.object(Path, "rename", autospec=True, side_effect=_failing_rename):
                with self.assertRaises(RuntimeError) as ctx:
                    pub.publish_site(bundle_dir)
            self.assertIn("previous site preserved at", str(ctx.exception))
            backups = list(preview_root.glob("._site.old.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "marker.txt").read_text(encoding="utf-8"), "PREVIOUS_SITE")

    def test_publish_home_local_preview_isolates_site_from_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path, ledger_path, preview_root = self._write_fixture(root)
            existing_slug_dir = preview_root / "ExistingSlug1234"
            existing_slug_dir.mkdir(parents=True)
            sentinel = existing_slug_dir / "index.html"
            sentinel.write_text("KEEP_ME", encoding="utf-8")

            code, payload = self._run_cli(
                [
                    "--config",
                    str(cfg_path),
                    "--ledger",
                    str(ledger_path),
                    "publish-home",
                    "--json",
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["action"], "publish-home")
            self.assertEqual(payload["publisher"], "local-preview")
            self.assertTrue((preview_root / "_site" / "index.html").is_file())
            self.assertTrue((preview_root / "_site" / "styles.css").is_file())
            self.assertTrue((preview_root / "_site" / "app.js").is_file())
            # Sibling slug directory remains completely untouched
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "KEEP_ME")

    def test_ssh_static_publish_site_targets_only_isolated_site_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle_dir = Path(td) / "bundle"
            home_renderer.render_homepage_bundle(home_renderer.HomepageConfig(), bundle_dir)

            pub = publishers.SshStaticPublisher(
                {
                    "host": "192.0.2.10",
                    "user": "deploy",
                    "port": 2222,
                    "identityFile": "~/.ssh/test_key",
                    "remoteDir": "/srv/orcashare",
                    "baseUrl": "https://share.example.com/",
                }
            )
            captured: dict[str, object] = {}

            def _fake_run(cmd, input=None, capture_output=True, timeout=60, check=False):
                captured["cmd"] = cmd
                captured["archive"] = input
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with mock.patch("publishers.subprocess.run", side_effect=_fake_run):
                res = pub.publish_site(bundle_dir)

            self.assertEqual(res["publisher"], "ssh-static")
            self.assertEqual(res["siteDir"], "_site")
            self.assertEqual(res["url"], "https://share.example.com/")
            self.assertEqual(res["remotePath"], "/srv/orcashare/_site")

            cmd = captured["cmd"]
            assert isinstance(cmd, list)
            remote_script = cmd[-1]
            self.assertIn("ROOT=/srv/orcashare;", remote_script)
            self.assertIn('LOCK="${ROOT}/._site.lock"', remote_script)
            self.assertIn('mkdir -- "$LOCK"', remote_script)
            self.assertIn('REL_DIR="$(mktemp -d "${ROOT}/._site_rel.XXXXXXXXXX")"', remote_script)
            self.assertIn('ln -s -- "$REL_NAME" "$LINK_TMP"', remote_script)
            self.assertIn('mv -Tf -- "$LINK_TMP" "$DEST"', remote_script)
            self.assertIn('ROLLBACK FAILED; backup preserved at ${OLD}', remote_script)
            self.assertIn('restored previous _site', remote_script)
            self.assertNotIn("robots.txt", remote_script)
            self.assertNotIn("SLUG=", remote_script)

            archive_bytes = captured["archive"]
            assert isinstance(archive_bytes, bytes)
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
                names = set(tf.getnames())
            self.assertIn("index.html", names)
            self.assertIn("styles.css", names)
            self.assertIn("app.js", names)

        with self.assertRaises(ValueError):
            publishers.SshStaticPublisher(
                {
                    "host": "192.0.2.10",
                    "user": "deploy",
                    "remoteDir": "/srv/../etc",
                    "baseUrl": "https://share.example.com",
                }
            )

        with self.assertRaises(NotImplementedError):
            publishers.OrcaArtifactsPublisher().publish_site(Path("."))

        # B4: http-upload must reject publish_site before sending any HTTP request
        http_pub = publishers.HttpUploadPublisher(
            {"uploadUrl": "https://upload.example.com/api", "baseUrl": "https://share.example.com"}
        )
        with mock.patch("publishers.urllib.request.urlopen") as m_open:
            with self.assertRaises(NotImplementedError):
                http_pub.publish_site(Path("."))
            m_open.assert_not_called()

    def test_ssh_remote_script_zero_read_window_and_double_failure_b3(self) -> None:
        bash_exe = (
            r"C:\Program Files\Git\bin\bash.exe"
            if os.name == "nt" and Path(r"C:\Program Files\Git\bin\bash.exe").is_file()
            else shutil.which("bash")
        )
        if not bash_exe:
            self.skipTest("No POSIX bash available to execute remote_script locally")

        def _to_posix(p: Path) -> str:
            s = p.resolve().as_posix()
            if os.name == "nt" and len(s) >= 2 and s[1] == ":":
                return f"/{s[0].lower()}{s[2:]}"
            return s

        def _make_archive(marker: str) -> bytes:
            with tempfile.TemporaryDirectory() as bd:
                bdir = Path(bd)
                (bdir / "index.html").write_text(marker, encoding="utf-8")
                return publishers.build_bundle_tar_gz(bdir)

        def _capture_remote_script(bundle_dir: Path) -> tuple[str, bytes]:
            pub = publishers.SshStaticPublisher(
                {
                    "host": "192.0.2.10",
                    "user": "deploy",
                    "remoteDir": "/srv/orcashare",
                    "baseUrl": "https://share.example.com",
                }
            )
            box: dict[str, object] = {}

            def _fake_run(cmd, input=None, capture_output=True, timeout=60, check=False):
                box["script"] = cmd[-1]
                box["archive"] = input
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with mock.patch("publishers.subprocess.run", side_effect=_fake_run):
                pub.publish_site(bundle_dir)
            return str(box["script"]), bytes(box["archive"])  # type: ignore[arg-type]

        env = dict(os.environ)
        if os.name == "nt":
            env["MSYS"] = "winsymlinks:sys"

        with tempfile.TemporaryDirectory() as td:
            tmp_base = Path(td)
            bdir = tmp_base / "b"
            bdir.mkdir()
            (bdir / "index.html").write_text("V1_HOME", encoding="utf-8")
            raw_script, v1_arc = _capture_remote_script(bdir)
            v2_arc = _make_archive("V2_HOME")

            root = tmp_base / "srv"
            root.mkdir()
            sibling = root / "KeepShare123456"
            sibling.mkdir()
            (sibling / "index.html").write_text("KEEP_SHARE", encoding="utf-8")
            root_posix = _to_posix(root)
            script = raw_script.replace("ROOT=/srv/orcashare;", f"ROOT='{root_posix}';", 1)

            # 1. Initial deploy creates atomic symlink _site -> ._site_rel.*
            p1 = subprocess.run([bash_exe, "-c", script], input=v1_arc, capture_output=True, env=env, check=False)
            self.assertEqual(p1.returncode, 0, p1.stderr.decode("utf-8", errors="replace"))
            chk1 = subprocess.run(
                [bash_exe, "-c", f"test -L '{root_posix}/_site' && cat '{root_posix}/_site/index.html'"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(chk1.returncode, 0, chk1.stderr)
            self.assertEqual(chk1.stdout.strip(), "V1_HOME")

            # 2. Repeat deploy replaces symlink via single mv -Tf with zero read window
            probe = (
                f"MV_LOG='{root_posix}/mv.log'; "
                "mv() { "
                f'  echo "pre=$(cat \'{root_posix}/_site/index.html\' 2>/dev/null || echo MISSING) args=$*" >> "$MV_LOG"; '
                '  command mv "$@"; '
                "}; "
            )
            p2 = subprocess.run([bash_exe, "-c", probe + script], input=v2_arc, capture_output=True, env=env, check=False)
            self.assertEqual(p2.returncode, 0, p2.stderr.decode("utf-8", errors="replace"))
            mv_lines = (root / "mv.log").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(mv_lines), 1, f"Expected single atomic mv -Tf, got: {mv_lines}")
            self.assertIn("pre=V1_HOME", mv_lines[0])
            self.assertIn("-Tf", mv_lines[0])
            chk2 = subprocess.run(
                [bash_exe, "-c", f"cat '{root_posix}/_site/index.html'"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(chk2.stdout.strip(), "V2_HOME")
            self.assertEqual((sibling / "index.html").read_text(encoding="utf-8"), "KEEP_SHARE")
            rels = [p.name for p in root.glob("._site_rel.*")]
            self.assertEqual(len(rels), 1, f"Old release dir should be pruned, found: {rels}")

            # 3. Legacy plain dir migration + DOUBLE FAILURE (install fails AND rollback fails)
            root_df = tmp_base / "srv_double_fail"
            legacy_site = root_df / "_site"
            legacy_site.mkdir(parents=True)
            (legacy_site / "index.html").write_text("LEGACY_V0", encoding="utf-8")
            root_df_posix = _to_posix(root_df)
            script_df = raw_script.replace("ROOT=/srv/orcashare;", f"ROOT='{root_df_posix}';", 1)
            fail_both = (
                "MV_N=0; "
                "mv() { "
                "  MV_N=$((MV_N + 1)); "
                '  if [ "$MV_N" -eq 1 ]; then command mv "$@"; return $?; fi; '
                "  return 1; "
                "}; "
            )
            p_df = subprocess.run([bash_exe, "-c", fail_both + script_df], input=v2_arc, capture_output=True, env=env, check=False)
            self.assertNotEqual(p_df.returncode, 0)
            err_df = p_df.stderr.decode("utf-8", errors="replace")
            self.assertIn("ROLLBACK FAILED; backup preserved at", err_df)
            self.assertNotIn("restored previous _site", err_df)
            backups = list(root_df.glob("._site.old.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "index.html").read_text(encoding="utf-8"), "LEGACY_V0")
            self.assertFalse((root_df / "._site.lock").exists())

            # 4. Legacy plain dir migration + normal rollback succeeds
            root_rb = tmp_base / "srv_rollback_ok"
            legacy_rb = root_rb / "_site"
            legacy_rb.mkdir(parents=True)
            (legacy_rb / "index.html").write_text("LEGACY_OK", encoding="utf-8")
            root_rb_posix = _to_posix(root_rb)
            script_rb = raw_script.replace("ROOT=/srv/orcashare;", f"ROOT='{root_rb_posix}';", 1)
            fail_swap_only = (
                "MV_N=0; "
                "mv() { "
                "  MV_N=$((MV_N + 1)); "
                '  if [ "$MV_N" -eq 2 ]; then return 1; fi; '
                '  command mv "$@"; '
                "}; "
            )
            p_rb = subprocess.run([bash_exe, "-c", fail_swap_only + script_rb], input=v2_arc, capture_output=True, env=env, check=False)
            self.assertNotEqual(p_rb.returncode, 0)
            err_rb = p_rb.stderr.decode("utf-8", errors="replace")
            self.assertIn("restored previous _site", err_rb)
            self.assertNotIn("ROLLBACK FAILED", err_rb)
            self.assertEqual((legacy_rb / "index.html").read_text(encoding="utf-8"), "LEGACY_OK")

    def test_session_renderer_footer_links_home_and_brand_stays_top(self) -> None:
        for host, app in (("orca", "Orca"), ("t3", "T3 Code")):
            doc = models.SessionDocument(
                session_id=f"sess-footer-{host}",
                title="Footer Link Check",
                provider="claude",
                source="domain-db" if host == "orca" else "t3-statev2",
                host=host,
                app=app,
                items=[
                    models.ChatItem(item_id="i1", kind="message", role="user", text="Hello", observed_at=1700000000000),
                    models.ChatItem(item_id="i2", kind="message", role="assistant", text="World", observed_at=1700000005000),
                ],
            )
            with tempfile.TemporaryDirectory() as td:
                out_dir = Path(td) / "bundle"
                renderer.render_bundle(doc, out_dir, mode="clean", style="mira")
                html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
                self.assertIn("<title>Footer Link Check | Session Share</title>", html_txt)
                self.assertIn('<a class="brand-wrap" href="#top"', html_txt)
                self.assertIn('<span class="brand-wordmark">Session Share</span>', html_txt)
                self.assertIn(
                    f'<a class="doc-footer-home" href="/">Session Share</a> · {app} · Claude · 纯净对话',
                    html_txt,
                )


if __name__ == "__main__":
    unittest.main()
