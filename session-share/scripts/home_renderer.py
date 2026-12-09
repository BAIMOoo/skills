"""Render the standalone Mira + Pixel product homepage bundle for session-share."""

from __future__ import annotations

import html
import importlib.util
import posixpath
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pixel_fonts
from pixel_fonts import build_font_face_css
from publishers import SLUG_RE
from renderer import DEFAULT_STYLE, VALID_STYLES, _COPY_ICON_SVG, _ORCA_MARK_SVG

DEFAULT_SITE_TITLE = "Session Share"
DEFAULT_REPO_URL = "https://github.com/BAIMOoo/skills"
TEMPLATE_DIR = Path(__file__).resolve().parent / "home_template"

_MODE_LABELS = {
    "clean": "纯净阅读",
    "standard": "含思考摘要",
    "full": "完整详情",
}
_CTRL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")


@dataclass
class FeaturedDemo:
    title: str
    url: str
    summary: str = ""
    meta: str = ""
    slug: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HomepageConfig:
    site_title: str = DEFAULT_SITE_TITLE
    default_style: str = DEFAULT_STYLE
    repo_url: str = DEFAULT_REPO_URL
    featured: list[FeaturedDemo] = field(default_factory=list)


def _esc(val: str) -> str:
    return html.escape(val, quote=True)


def is_safe_repo_url(url: str) -> bool:
    """Allow only explicit http(s) URLs with a non-empty hostname and valid port (1..65535)."""
    u = (url or "").strip()
    if not u or _CTRL_OR_SPACE_RE.search(u):
        return False
    try:
        parts = urlsplit(u)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if not parts.netloc or not parts.hostname:
        return False
    hostport = parts.netloc.rsplit("@", 1)[-1]
    if hostport.startswith("["):
        _, _, after = hostport.partition("]")
        if after.startswith(":") and not after[1:].isdigit():
            return False
    elif ":" in hostport:
        _, _, raw_port = hostport.rpartition(":")
        if not raw_port.isdigit():
            return False
    if port is not None and not (1 <= port <= 65535):
        return False
    return True


def is_safe_demo_url(url: str) -> bool:
    """Allow http(s) URLs with valid host/port, or strict single-slash same-origin root-relative paths."""
    u = (url or "").strip()
    if not u or _CTRL_OR_SPACE_RE.search(u):
        return False
    if u.startswith("/"):
        if u.startswith("//") or "\\" in u:
            return False
        try:
            parts = urlsplit(u)
        except ValueError:
            return False
        if parts.scheme != "" or parts.netloc != "":
            return False
        path = parts.path
        if not path.startswith("/") or path.startswith("//") or "//" in path:
            return False
        segs = path.split("/")
        if "." in segs or ".." in segs:
            return False
        norm = posixpath.normpath(path)
        return norm.startswith("/") and not norm.startswith("//")
    return is_safe_repo_url(u)


def diagnose_cjk_pixel_font_warnings(assets_dir: Path) -> list[str]:
    """Return actionable warnings when Fusion Pixel CJK/mono bitmap subsets were not embedded."""
    prop_ok = (assets_dir / pixel_fonts._CJK_PROP_OUT_NAME).is_file()
    mono_ok = (assets_dir / pixel_fonts._CJK_MONO_OUT_NAME).is_file()
    if prop_ok and mono_ok:
        return []
    cache_dir = pixel_fonts._resolve_cjk_cache_dir()
    missing_src = [
        name
        for name in (pixel_fonts._CJK_PROP_CACHE_NAME, pixel_fonts._CJK_MONO_CACHE_NAME)
        if not (cache_dir / name).is_file()
    ]
    if missing_src:
        return [
            "Pixel CJK/mono bitmap fonts were not subsetted because source font file(s) "
            f"({', '.join(missing_src)}) were not found in '{cache_dir}'. "
            "Latin pixel fonts remain embedded; CJK text will fall back to system fonts until "
            "Fusion Pixel 12px WOFF2 files are cached there (or ORCA_SHARE_FONT_CACHE is set)."
        ]
    if importlib.util.find_spec("fontTools") is None:
        return [
            "Pixel CJK/mono bitmap fonts were not subsetted because Python package 'fontTools' "
            "is not installed. Install 'fonttools[woff]' (or fonttools + brotli) to embed CJK bitmap subsets."
        ]
    return [
        "Pixel CJK/mono bitmap font subsetting failed (ensure 'fonttools' and 'brotli' are installed "
        f"and source fonts under '{cache_dir}' are readable); CJK text will fall back to system fonts."
    ]


def _build_entry_meta(entry: dict[str, Any]) -> str:
    parts: list[str] = []
    host = str(entry.get("host") or "orca").strip().lower()
    parts.append("T3 Code" if host == "t3" else "Orca")

    mode = str(entry.get("mode") or "clean").strip().lower()
    if mode in _MODE_LABELS:
        parts.append(_MODE_LABELS[mode])

    rng = entry.get("range") if isinstance(entry.get("range"), dict) else {}
    stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
    turn_count = rng.get("count") or stats.get("userTurns")
    if isinstance(turn_count, int) and turn_count > 0:
        if rng and rng.get("wholeSession") is False:
            parts.append(f"局部截取 · {turn_count} 轮")
        else:
            parts.append(f"{turn_count} 轮对话")

    updated = str(entry.get("updatedAt") or entry.get("createdAt") or "").strip()
    if len(updated) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", updated):
        parts.append(updated[:10])
    return " · ".join(parts)


def resolve_homepage_data(
    config: dict[str, Any],
    ledger: dict[str, Any],
    *,
    style_override: str | None = None,
    strict: bool = False,
) -> tuple[HomepageConfig, list[str]]:
    """Resolve homepage metadata and explicitly curated featured demos from local config & active ledger."""
    home_cfg = config.get("homepage") if isinstance(config.get("homepage"), dict) else {}
    warnings: list[str] = []

    raw_style = (
        (style_override or "").strip().lower()
        or str(home_cfg.get("defaultStyle") or "").strip().lower()
        or str(config.get("defaultStyle") or "").strip().lower()
        or DEFAULT_STYLE
    )
    if raw_style not in VALID_STYLES:
        msg = f"Unsupported homepage style '{raw_style}', falling back to '{DEFAULT_STYLE}'."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)
        raw_style = DEFAULT_STYLE

    site_title = str(home_cfg.get("siteTitle") or DEFAULT_SITE_TITLE).strip() or DEFAULT_SITE_TITLE

    raw_repo = str(home_cfg.get("repoUrl") or "").strip()
    if raw_repo:
        if is_safe_repo_url(raw_repo):
            repo_url = raw_repo
        else:
            msg = f"Unsafe homepage repoUrl '{raw_repo}' ignored; using default repository URL."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            repo_url = DEFAULT_REPO_URL
    else:
        repo_url = DEFAULT_REPO_URL

    shares = ledger.get("shares") if isinstance(ledger, dict) and isinstance(ledger.get("shares"), list) else []
    all_by_slug: dict[str, dict[str, Any]] = {}
    active_by_slug: dict[str, dict[str, Any]] = {}
    for entry in shares:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug") or "").strip()
        if not slug:
            continue
        all_by_slug.setdefault(slug, entry)
        if entry.get("status") == "active" and slug not in active_by_slug:
            active_by_slug[slug] = entry

    featured: list[FeaturedDemo] = []
    seen_urls: set[str] = set()

    raw_slugs = home_cfg.get("featuredSlugs")
    if raw_slugs is not None and not isinstance(raw_slugs, list):
        msg = "homepage.featuredSlugs must be a JSON array."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)
        raw_slugs = []

    for item in raw_slugs or []:
        if isinstance(item, str):
            slug = item.strip()
            override_title = ""
            override_summary = ""
            override_meta = ""
        elif isinstance(item, dict):
            slug = str(item.get("slug") or "").strip()
            override_title = str(item.get("title") or "").strip()
            override_summary = str(item.get("summary") or "").strip()
            override_meta = str(item.get("meta") or "").strip()
        else:
            msg = f"Invalid featuredSlugs entry '{item!r}' skipped."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            continue

        if not SLUG_RE.match(slug):
            msg = f"Invalid featured slug '{slug}' skipped."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            continue

        entry = active_by_slug.get(slug)
        if entry is None:
            known = all_by_slug.get(slug)
            if known is not None:
                status = str(known.get("status") or "unknown")
                msg = f"Featured slug '{slug}' is not active (status={status}) and was skipped."
            else:
                msg = f"Featured slug '{slug}' was not found in active ledger and was skipped."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            continue

        raw_url = str(entry.get("url") or "").strip()
        if is_safe_demo_url(raw_url):
            demo_url = raw_url
        else:
            if raw_url.lower().startswith("file:"):
                warnings.append(
                    f"Featured slug '{slug}' has a local file URL; using root-relative path '/{slug}/' instead."
                )
            demo_url = f"/{slug}/"

        if demo_url in seen_urls:
            continue
        seen_urls.add(demo_url)
        featured.append(
            FeaturedDemo(
                title=override_title or str(entry.get("title") or slug).strip(),
                url=demo_url,
                summary=override_summary,
                meta=override_meta or _build_entry_meta(entry),
                slug=slug,
            )
        )

    raw_items = home_cfg.get("featuredItems")
    if raw_items is not None and not isinstance(raw_items, list):
        msg = "homepage.featuredItems must be a JSON array."
        if strict:
            raise ValueError(msg)
        warnings.append(msg)
        raw_items = []

    for item in raw_items or []:
        if not isinstance(item, dict):
            msg = f"Invalid featuredItems entry '{item!r}' skipped."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not is_safe_demo_url(url):
            msg = f"Skipped featuredItems entry with missing title or unsafe URL: '{url}'."
            if strict:
                raise ValueError(msg)
            warnings.append(msg)
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        featured.append(
            FeaturedDemo(
                title=title,
                url=url,
                summary=str(item.get("summary") or "").strip(),
                meta=str(item.get("meta") or "").strip(),
                slug=None,
            )
        )

    return (
        HomepageConfig(
            site_title=site_title,
            default_style=raw_style,
            repo_url=repo_url,
            featured=featured,
        ),
        warnings,
    )


def _render_demos_html(featured: list[FeaturedDemo]) -> str:
    safe_featured = [demo for demo in featured if demo.title.strip() and is_safe_demo_url(demo.url)]
    if not safe_featured:
        sample_json = (
            '{\n'
            '  "homepage": {\n'
            '    "defaultStyle": "mira",\n'
            '    "featuredSlugs": ["ExampleSlug1234"],\n'
            '    "featuredItems": [\n'
            '      {\n'
            '        "title": "公开示例标题",\n'
            '        "url": "/ExampleSlug5678/",\n'
            '        "summary": "一句简明导语说明这份对话解决的问题。",\n'
            '        "meta": "Orca · 纯净阅读 · 6 轮对话"\n'
            '      }\n'
            '    ]\n'
            '  }\n'
            '}'
        )
        return (
            '<div class="empty-demos">'
            '<p>当前尚未配置精选公开示例。普通非公开直链不会自动暴露在主页上，如需展示少量样本，请在本机 '
            '<code>~/.orca/session-share.json</code> 中显式添加 <code>homepage.featuredSlugs</code> 或 '
            '<code>homepage.featuredItems</code>，再重新执行 <code>publish-home</code>。</p>'
            '<div class="code-block">'
            '<div class="code-head">'
            '<span class="code-lang">json</span>'
            f'<button type="button" class="copy-btn" data-copy aria-label="复制配置示例">{_COPY_ICON_SVG}<span>复制</span></button>'
            '</div>'
            f'<pre><code class="language-json">{_esc(sample_json)}</code></pre>'
            '</div>'
            '</div>'
        )

    grid_cls = "demo-grid single" if len(safe_featured) == 1 else "demo-grid"
    cards: list[str] = []
    for demo in safe_featured:
        safe_url = _esc(demo.url.strip())
        safe_title = _esc(demo.title.strip())
        summary_html = f'<p class="demo-summary">{_esc(demo.summary.strip())}</p>' if demo.summary.strip() else ""
        meta_html = f'<div class="demo-meta">{_esc(demo.meta.strip())}</div>' if demo.meta.strip() else ""
        cards.append(
            f'<a class="demo-card" data-demo-link="true" data-base-href="{safe_url}" href="{safe_url}">'
            f'<div class="demo-card-top"><h3>{safe_title}</h3><span class="demo-arrow" aria-hidden="true">↗</span></div>'
            f'{summary_html}'
            f'{meta_html}'
            f'</a>'
        )
    return f'<div class="{grid_cls}">{"".join(cards)}</div>'


def render_homepage_bundle(home_cfg: HomepageConfig, out_dir: Path) -> Path:
    """Render index.html, styles.css, app.js, and subsetted pixel font assets into out_dir."""
    dest = out_dir.resolve()
    assets_dir = dest / "assets"
    dest.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)

    html_tpl = (TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
    css_tpl = (TEMPLATE_DIR / "styles.css").read_text(encoding="utf-8")
    js_src = (TEMPLATE_DIR / "app.js").read_text(encoding="utf-8")

    style = home_cfg.default_style if home_cfg.default_style in VALID_STYLES else DEFAULT_STYLE
    repo_url = home_cfg.repo_url if is_safe_repo_url(home_cfg.repo_url) else DEFAULT_REPO_URL
    demos_html = _render_demos_html(home_cfg.featured)

    rendered_html = (
        html_tpl
        .replace("__DEFAULT_STYLE__", _esc(style))
        .replace("__SITE_TITLE__", _esc(home_cfg.site_title))
        .replace("__REPO_URL__", _esc(repo_url))
        .replace("__ORCA_MARK_SVG__", _ORCA_MARK_SVG)
        .replace("__COPY_ICON_SVG__", _COPY_ICON_SVG)
        .replace("__DEMOS_HTML__", demos_html)
    )

    used_text = rendered_html + "\n" + js_src
    pixel_font_css = build_font_face_css(used_text=used_text, assets_dir=assets_dir)
    rendered_css = css_tpl.replace("/*__PIXEL_FONT_CSS__*/", pixel_font_css, 1)

    (dest / "index.html").write_text(rendered_html, encoding="utf-8")
    (dest / "styles.css").write_text(rendered_css, encoding="utf-8")
    (dest / "app.js").write_text(js_src, encoding="utf-8")
    return dest
