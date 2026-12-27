"""Image search, image generation and character background/scene helpers.

Moved out of ``app.py`` (R02). This module never imports ``app``: every value
that used to be an ``app`` module global is injected explicitly, either as a
keyword argument (``static_dir`` for the provider/download helpers) or through
:class:`ImageDeps` for the background/scene helpers. ``image_crawler`` and
``poji.core`` are the only non-stdlib imports.

Public API
----------
Pure helpers (no dependencies):
    ImagegenConfigError, imagegen_endpoint, scene_english_query,
    parse_bing_image_page, find_background, find_related_background
Search/download providers:
    assist_image_search, bing_image_search, so_image_search,
    safebooru_image_search, image_search_results, download_remote_image
Background / scene (dependencies via ``deps=ImageDeps(...)``):
    persist_scene_preview, archive_scene_background, generate_ai_image,
    search_fallback_background, generate_scene_background, prepare_auto_scene
Dependency container / convenience binder:
    ImageDeps, ImageService

Behavior and data shapes are unchanged from ``app.py``; see the module-level
function docstrings for the dependency contract of each entry point.
"""
from __future__ import annotations

import html
import json
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import image_crawler

from ..core.http_client import http_json as default_http_json
from ..core.utils import safe_static_path as core_safe_static_path
from ..core.utils import slugify as default_slugify

__all__ = [
    "ImagegenConfigError",
    "imagegen_endpoint",
    "scene_english_query",
    "parse_bing_image_page",
    "find_background",
    "find_related_background",
    "bing_image_search",
    "so_image_search",
    "safebooru_image_search",
    "image_search_results",
    "assist_image_search",
    "download_remote_image",
    "ImageDeps",
    "ImageService",
    "persist_scene_preview",
    "archive_scene_background",
    "generate_ai_image",
    "search_fallback_background",
    "generate_scene_background",
    "prepare_auto_scene",
]

# A path, or a callable returning the current path. The callable form lets the
# app keep one ImageService while tests/entry points redirect ``STATIC_DIR``.
StaticDir = Path | str | Callable[[], Path | str]

_SCENE_IMAGE_CACHE: dict = {}
_SCENE_CACHE_TTL = 1800


class ImagegenConfigError(ValueError):
    """Image generation is unavailable because of missing configuration."""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def imagegen_endpoint(base_url: str) -> str:
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/images/generations"):
        return base
    if base.endswith("/images"):
        return base + "/generations"
    return base + "/images/generations"


def scene_english_query(query: str) -> str:
    replacements = [
        ("海边", "seaside"), ("海风", "sea breeze"), ("黄昏", "sunset"), ("傍晚", "dusk"),
        ("夜晚", "night"), ("深夜", "midnight"), ("雨夜", "rainy night"), ("下雨", "rain"),
        ("雨天", "rainy day"), ("清晨", "morning"), ("早晨", "morning"), ("阳光", "sunlight"),
        ("房间", "room"), ("窗边", "window"), ("咖啡", "cafe"), ("学校", "school"),
        ("教室", "classroom"), ("公园", "park"), ("城市", "city"), ("街道", "street"),
        ("天台", "rooftop"), ("森林", "forest"), ("樱花", "cherry blossom"), ("雪", "snow"),
        ("神社", "shrine"), ("图书馆", "library"), ("车站", "station"), ("海边", "seaside"),
        ("场景", " "), ("背景", " "), ("壁纸", " "),
    ]
    result = query or ""
    for zh, en in replacements:
        result = result.replace(zh, f" {en} ")
    result = " ".join(result.split())
    if not re.search(r"[a-zA-Z]", result):
        result = "anime scenery background"
    elif "anime" not in result.lower():
        result = f"anime scenery {result}"
    return result[:120]


def parse_bing_image_page(page: str, query: str, limit: int, source_label: str = "Bing 图片") -> list[dict]:
    found = []
    seen = set()
    for match in re.finditer(r"murl&quot;:&quot;(.*?)&quot;,&quot;turl&quot;:&quot;(.*?)&quot;", page, re.S):
        image_url = html.unescape(match.group(1)).replace("\\/", "/")
        thumb_url = html.unescape(match.group(2)).replace("\\/", "/")
        if not image_url.startswith(("http://", "https://")) or image_url in seen:
            continue
        seen.add(image_url)
        found.append({
            "url": image_url,
            "thumbnail": thumb_url or image_url,
            "fallback_url": thumb_url or image_url,
            "title": (query + " · " + source_label)[:80],
            "source": source_label,
        })
        if len(found) >= max(1, min(20, limit)):
            break
    return found


def find_background(char: dict, name: str) -> dict | None:
    wanted = re.sub(r"\s+", "", name or "").lower()
    if not wanted:
        return None
    for bg in char.get("backgrounds", []):
        if not isinstance(bg, dict):
            continue
        candidates = [str(bg.get("name") or ""), str(bg.get("id") or "")] + [str(t) for t in (bg.get("tags") or [])]
        for candidate in candidates:
            probe = re.sub(r"\s+", "", candidate).lower()
            # Do not let a generic tag swallow a more specific request:
            # "冬天的海边" must not resolve to an existing "海边" background.
            if probe and (probe == wanted or wanted in probe):
                return bg
    return None


def find_related_background(char: dict, name: str) -> dict | None:
    """Semantic fallback so a library with '雨天窗边' satisfies '雨夜街道'."""
    groups = [
        (("雨",), ("雨",)),
        (("海", "沙滩", "浪"), ("海",)),
        (("夜", "月", "星"), ("夜",)),
        (("咖啡", "奶茶"), ("咖啡",)),
        (("学校", "教室", "校园"), ("校", "学")),
        (("公园", "长椅", "散步"), ("公园", "长椅")),
        (("城市", "街道", "街头"), ("城市", "街")),
        (("雪", "冬"), ("雪",)),
        (("樱花", "花"), ("樱", "花")),
        (("森林", "树", "林"), ("森林", "树", "林")),
        (("图书馆", "书架"), ("图书", "书")),
        (("窗", "房间", "室内"), ("窗", "房间", "室内")),
    ]
    for scene_words, bg_words in groups:
        if any(word in (name or "") for word in scene_words):
            for bg in char.get("backgrounds", []):
                bg_name = str((bg or {}).get("name") or "")
                if any(word in bg_name for word in bg_words):
                    return bg
    return None


# ---------------------------------------------------------------------------
# Keyless image search providers
# ---------------------------------------------------------------------------

def bing_image_search(query: str, settings: dict, limit: int = 8) -> list[dict]:
    """Search images on Bing Images, with HTML/async and CN fallbacks.

    Only image URLs are returned; the actual image is downloaded by the caller
    into static/assets/backgrounds so the background does not depend on hotlinks.
    """
    q = (query or "scenery").strip()[:120]
    base_params = {"q": q, "form": "HDRSC2", "first": 1, "adlt": "strict", "mkt": "zh-CN", "setlang": "zh-Hans"}
    if (settings.get("crawler") or {}).get("license_filter", True):
        base_params["qft"] = "+filterui:license-L2_L3_L4+filterui:photo-photo"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    }
    errors = []
    for host, label in [
        ("https://www.bing.com/images/search?", "Bing 图片"),
        ("https://cn.bing.com/images/search?", "Bing 图片"),
        ("https://www.bing.com/images/async?", "Bing 图片"),
    ]:
        try:
            params = dict(base_params)
            if "/async?" in host:
                params = {"q": q, "first": 1, "count": max(10, limit), "adlt": "strict"}
            req = urllib.request.Request(host + urllib.parse.urlencode(params), headers=headers)
            with urllib.request.urlopen(req, timeout=25) as r:
                page = r.read().decode("utf-8", "replace")
            found = parse_bing_image_page(page, q, limit, label)
            if found:
                return found
        except Exception as e:
            errors.append(e)
    if errors:
        raise errors[-1]
    return []


def so_image_search(query: str, limit: int = 20) -> list[dict]:
    """360 Image search (Chinese-friendly, no key)."""
    q = (query or "风景").strip()
    url = "https://image.so.com/j?" + urllib.parse.urlencode({
        "q": q, "src": "srp", "correct": q, "sn": 0, "pn": max(10, min(45, limit)),
    })
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Referer": "https://image.so.com/",
    })
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    found = []
    for item in data.get("list") or []:
        image_url = str(item.get("img") or "").strip()
        thumb = str(item.get("thumb") or "").strip()
        if not image_url.startswith(("http://", "https://")):
            continue
        found.append({
            "url": image_url,
            "thumbnail": thumb or image_url,
            "fallback_url": thumb or image_url,
            "title": str(item.get("title") or q)[:80],
            "source": "360 图片",
        })
        if len(found) >= limit:
            break
    return found


def safebooru_image_search(query: str, limit: int = 12) -> list[dict]:
    """Safe anime/scenery image search via Safebooru's public JSON API."""
    tags = scene_english_query(query)

    def fetch(tag_text: str):
        query_url = "https://safebooru.org/index.php?" + urllib.parse.urlencode({
            "page": "dapi", "s": "post", "q": "index", "json": 1,
            "tags": tag_text, "limit": max(5, min(30, limit)), "pid": 0,
        })
        req = urllib.request.Request(query_url, headers={"User-Agent": "PojiLauncher/1.0"})
        with urllib.request.urlopen(req, timeout=18) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    data = fetch(tags)
    if (not isinstance(data, list) or not data) and tags != "scenery":
        try:
            data = fetch("scenery")
        except Exception:
            data = []
    found = []
    if not isinstance(data, list):
        return []
    for item in data:
        file_url = str(item.get("file_url") or item.get("sample_url") or "").strip()
        preview = str(item.get("preview_url") or item.get("sample_url") or "").strip()
        if not file_url.startswith(("http://", "https://")):
            continue
        found.append({
            "url": file_url,
            "thumbnail": preview or file_url,
            "fallback_url": preview or file_url,
            "title": "动漫场景 · Safebooru",
            "source": "Safebooru 动漫",
        })
        if len(found) >= limit:
            break
    return found


def image_search_results(query: str, settings: dict, limit: int = 30, source: str = "all") -> list[dict]:
    """Aggregate several keyless image sources and de-duplicate by URL."""
    q = (query or "scenery").strip()[:120]
    clean_q = re.sub(r"(场景|背景|壁纸|高清|图片|素材)", " ", q)
    clean_q = " ".join(clean_q.split()).strip() or q
    wanted = (source or "all").lower()
    providers = []
    if wanted in ("all", "so360", "360", "so"):
        providers.append(("360", lambda: so_image_search(clean_q, min(45, limit))))
    if wanted in ("all", "bing"):
        providers.append(("bing", lambda: bing_image_search(q, settings, min(24, limit))))
    if wanted in ("all", "safebooru"):
        providers.append(("safebooru", lambda: safebooru_image_search(q, min(20, limit))))
    results = []
    seen = set()
    for _name, provider in providers:
        try:
            items = provider()
        except Exception:
            items = []
        for item in items:
            image_url = item.get("url")
            if not image_url or image_url in seen:
                continue
            seen.add(image_url)
            results.append(item)
            if len(results) >= max(1, min(60, limit)):
                return results
    return results


# ---------------------------------------------------------------------------
# Download + assist helpers (static_dir injected explicitly)
# ---------------------------------------------------------------------------

def _resolve_static_dir(value: StaticDir | None) -> Path:
    if callable(value):
        value = value()
    if value is None:
        raise ValueError("static_dir is required")
    return Path(value)


def assist_image_search(
    topic: str,
    site_type: str = "general",
    limit: int = 9,
    settings: dict | None = None,
    *,
    static_dir: StaticDir,
    crawler: Any = image_crawler,
) -> dict:
    """Use the standalone image_crawler.py file for the auxiliary image widget."""
    settings = settings or {}
    try:
        limit = max(1, min(12, int(limit or 9)))
    except Exception:
        limit = 9
    license_filter = bool((settings.get("crawler") or {}).get("license_filter", False))
    return crawler.crawl_images(
        topic,
        site_type,
        limit,
        asset_dir=str(_resolve_static_dir(static_dir) / "assets" / "assist"),
        asset_url_prefix="/assets/assist",
        license_filter=license_filter,
    )


def download_remote_image(
    image_url: str,
    prefix: str = "scene",
    *,
    static_dir: StaticDir,
    urlopen: Callable[..., Any] | None = None,
) -> dict:
    if not image_url.startswith(("http://", "https://")):
        raise ValueError("图片 URL 必须是 http/https")
    parsed_host = urllib.parse.urlparse(image_url).netloc.lower()
    if "so.com" in parsed_host or "photophoto" in parsed_host or "qhimgs" in parsed_host:
        referer = "https://image.so.com/"
    elif "safebooru" in parsed_host:
        referer = "https://safebooru.org/"
    else:
        referer = "https://www.bing.com/"
    req = urllib.request.Request(image_url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Referer": referer,
    })
    opener = urlopen or urllib.request.urlopen
    with opener(req, timeout=30) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        raw = r.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("图片超过 16MB")
    if not ctype.startswith("image/"):
        raise ValueError("URL 返回的不是图片")
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(ctype.split(";")[0], ".jpg")
    base = _resolve_static_dir(static_dir)
    dest = base / "assets" / "backgrounds" / f"{prefix}-{int(time.time())}-{secrets.token_hex(3)}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return {"path": dest.relative_to(base).as_posix(), "source_url": image_url, "content_type": ctype}


# ---------------------------------------------------------------------------
# Dependency container
# ---------------------------------------------------------------------------

def _default_logger(message: str) -> None:
    print(message, flush=True)


def _need(deps: "ImageDeps", name: str, purpose: str) -> Any:
    value = getattr(deps, name)
    if value is None:
        raise ValueError(
            f"ImageDeps.{name} is required for {purpose}; "
            "inject the corresponding app dependency explicitly"
        )
    return value


@dataclass
class ImageDeps:
    """Dependencies that the image/scene helpers previously read from ``app``.

    ``static_dir`` is required (a ``Path``, string, or callable returning the
    current value, e.g. ``lambda: STATIC_DIR``). The remaining app dependencies
    default to ``None`` and are validated with a clear error when an operation
    actually needs them:

    ==========================  ==================================================
    field                       app.py / service equivalent
    ==========================  ==================================================
    ``load_settings``           ``load_settings``
    ``load_character``          ``load_character`` / CharacterService.load wrapper
    ``save_character``          ``save_character`` / CharacterService.save wrapper
    ``save_data_url``           ``save_data_url`` (only for b64 imagegen results)
    ``derive_background_tags``  ``derive_background_tags`` from the character
                                service (carries the background library constants)
    ``character_lock``          app ``_CHARACTER_LOCK`` (shared with all other
                                character writers; required for writes)
    ``safe_static_path``        optional; ``safe_static_path(rel, static_dir)``
                                from ``poji.core.utils`` is used by default
    ``http_json``               optional; ``poji.core.http_client.http_json``
    ``slugify``                 optional; ``poji.core.utils.slugify``
    ==========================  ==================================================

    Injectable operation hooks (production defaults are this module's
    functions; tests pass fakes so no network or data writes are needed):

    * ``search_results(query, settings, limit=30, source="all") -> list[dict]``
      replaces :func:`image_search_results`.
    * ``download_image(image_url, prefix="scene") -> dict`` replaces
      :func:`download_remote_image` for the high-level scene flows.
    * ``generate_image(prompt, settings=None, timeout=120) -> dict`` replaces
      :func:`generate_ai_image` for the high-level scene flows.
    * ``crawler`` replaces the ``image_crawler`` module for assist search.
    * ``scene_image_cache`` is the persistent cache dict used by
      :func:`prepare_auto_scene` (``ImageService`` creates one if omitted;
      the module-level cache is used when calling the free function directly).
    * ``run_in_background(fn)`` starts the archive task; default spawns a
      daemon thread exactly like the old code. Tests pass ``lambda fn: fn()``.
    * ``logger(message)`` receives the auto-scene AI failure log line.
    * ``urlopen`` replaces ``urllib.request.urlopen`` for A.I. result URLs.
    """

    static_dir: StaticDir
    load_settings: Callable[[], dict] | None = None
    load_character: Callable[[str], dict | None] | None = None
    save_character: Callable[[dict], Any] | None = None
    save_data_url: Callable[..., str] | None = None
    derive_background_tags: Callable[[dict], list[str]] | None = None
    safe_static_path: Callable[[str], Path | None] | None = None
    http_json: Callable[..., tuple[int, Any]] = default_http_json
    slugify: Callable[[str, str], str] = default_slugify
    character_lock: Any = None
    search_results: Callable[..., list[dict]] | None = None
    download_image: Callable[[str, str], dict] | None = None
    generate_image: Callable[..., dict] | None = None
    crawler: Any = image_crawler
    scene_image_cache: dict | None = None
    run_in_background: Callable[[Callable[[], None]], None] | None = None
    logger: Callable[[str], None] | None = _default_logger
    urlopen: Callable[..., Any] | None = None


def _static_dir(deps: ImageDeps) -> Path:
    return _resolve_static_dir(deps.static_dir)


def _safe_static(deps: ImageDeps, rel: str) -> Path | None:
    if deps.safe_static_path is not None:
        return deps.safe_static_path(rel)
    return core_safe_static_path(rel, _static_dir(deps))


def _search_images(deps: ImageDeps, query: str, settings: dict, limit: int = 30, source: str = "all") -> list[dict]:
    fn = deps.search_results or image_search_results
    return fn(query, settings, limit, source)


def _download_image(deps: ImageDeps, image_url: str, prefix: str = "scene") -> dict:
    if deps.download_image is not None:
        return deps.download_image(image_url, prefix)
    return download_remote_image(image_url, prefix, static_dir=_static_dir(deps))


def _generate_image(deps: ImageDeps, prompt: str, settings: dict | None = None, timeout: int = 120) -> dict:
    if deps.generate_image is not None:
        return deps.generate_image(prompt, settings, timeout)
    return generate_ai_image(prompt, settings, timeout, deps=deps)


# ---------------------------------------------------------------------------
# Character background / scene persistence
# ---------------------------------------------------------------------------

def persist_scene_preview(
    character_id: str,
    scene_id: str,
    scene_name: str,
    preview_url: str,
    source_url: str,
    *,
    deps: ImageDeps,
) -> None:
    """Persist the external preview immediately so the scene is switchable."""
    if not preview_url:
        return
    load_character = _need(deps, "load_character", "persist_scene_preview")
    save_character = _need(deps, "save_character", "persist_scene_preview")
    derive_tags = _need(deps, "derive_background_tags", "persist_scene_preview")
    lock = _need(deps, "character_lock", "persist_scene_preview")
    with lock:
        char = load_character(character_id)
        if not char:
            return
        existing = find_background(char, scene_name)
        if existing:
            if not existing.get("image"):
                existing["image"] = preview_url
                existing["source"] = source_url
                existing["source_type"] = "crawler_preview"
            existing["tags"] = derive_tags(existing)
            save_character(char)
            return
        bg = {
            "id": scene_id,
            "name": scene_name,
            "image": preview_url,
            "source": source_url,
            "source_type": "crawler_preview",
            "tags": derive_tags({"id": scene_id, "name": scene_name, "tags": [scene_name]}),
            "fit": "cover",
            "scale": 100,
            "posX": 50,
            "posY": 50,
            "auto": True,
        }
        char.setdefault("backgrounds", []).append(bg)
        save_character(char)


def archive_scene_background(
    character_id: str,
    scene_name: str,
    image_url: str,
    fallback_url: str,
    source_url: str,
    *,
    deps: ImageDeps,
) -> None:
    """Download, rename and archive a crawled scene image into the character."""
    load_character = _need(deps, "load_character", "archive_scene_background")
    save_character = _need(deps, "save_character", "archive_scene_background")
    derive_tags = _need(deps, "derive_background_tags", "archive_scene_background")
    lock = _need(deps, "character_lock", "archive_scene_background")
    slugify_fn = deps.slugify
    try:
        downloaded = None
        last_error = None
        for candidate in dict.fromkeys(x for x in (image_url, fallback_url) if x):
            try:
                downloaded = _download_image(deps, candidate, f"{character_id}-{slugify_fn(scene_name, 'scene')}")
                break
            except Exception as e:
                last_error = e
        if not downloaded:
            return
        with lock:
            char = load_character(character_id)
            if not char:
                return
            existing = find_background(char, scene_name)
            if existing:
                if str(existing.get("image") or "").startswith("http") or existing.get("source_type") == "crawler_preview":
                    existing["image"] = downloaded["path"]
                    existing["source"] = source_url
                    existing["source_type"] = "crawler"
                    existing["tags"] = derive_tags(existing)
                    save_character(char)
                return
            bg_id = f"auto_{slugify_fn(scene_name, 'scene')}_{int(time.time())}"
            char.setdefault("backgrounds", []).append({
                "id": bg_id,
                "name": scene_name,
                "image": downloaded["path"],
                "source": source_url,
                "source_type": "crawler",
                "tags": derive_tags({"id": bg_id, "name": scene_name, "tags": [scene_name]}),
                "fit": "cover",
                "scale": 100,
                "posX": 50,
                "posY": 50,
                "auto": True,
            })
            save_character(char)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Image generation and high-level scene resolution
# ---------------------------------------------------------------------------

def generate_ai_image(
    prompt: str,
    settings: dict | None = None,
    timeout: int = 120,
    *,
    deps: ImageDeps,
) -> dict:
    """Call the configured image generation API and archive the result.

    Raises ImagegenConfigError for missing config, RuntimeError for API errors.
    Both a service base (…/v1) and a full endpoint (…/images/generations) work.
    """
    if not settings:
        loader = _need(deps, "load_settings", "generate_ai_image() without explicit settings")
        settings = loader()
    cfg = settings.get("imagegen") or {}
    if not cfg.get("enabled") or not cfg.get("api_key"):
        raise ImagegenConfigError("还没有开启生图 API")
    prompt = str(prompt or "").strip()
    if not prompt:
        raise ValueError("缺少生图提示词")
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise ImagegenConfigError("缺少生图 Base URL")
    endpoint = imagegen_endpoint(base)
    payload = {
        "model": cfg.get("model") or "gpt-image-1",
        "prompt": prompt,
        "n": 1,
        "size": "1024x1024",
        "response_format": "b64_json",
    }
    headers = {"Authorization": "Bearer " + str(cfg.get("api_key") or "")}
    status, data = deps.http_json(endpoint, payload, headers, timeout=timeout)
    if status == 400 and isinstance(data, dict):
        retry_payload = {k: v for k, v in payload.items() if k != "response_format"}
        status, data = deps.http_json(endpoint, retry_payload, headers, timeout=timeout)
    if status >= 400:
        msg = data.get("error") if isinstance(data, dict) else None
        if isinstance(msg, dict):
            msg = msg.get("message")
        raise RuntimeError(str(msg or f"生图失败（HTTP {status}）"))
    item = (data.get("data") or [{}])[0] if isinstance(data, dict) else {}
    if item.get("b64_json"):
        save_data_url = _need(deps, "save_data_url", "generate_ai_image b64_json response")
        rel = save_data_url("data:image/png;base64," + item["b64_json"], "backgrounds", "ai-background")
        return {"path": rel, "url": "/" + rel}
    if item.get("url"):
        opener = deps.urlopen or urllib.request.urlopen
        with opener(item["url"], timeout=60) as r:
            raw = r.read()
        dest = _safe_static(deps, f"assets/backgrounds/ai-{int(time.time())}-{secrets.token_hex(3)}.png")
        if dest is None:
            raise RuntimeError("无法写入背景图片目录")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        rel = dest.relative_to(_static_dir(deps).resolve()).as_posix()
        return {"path": rel, "url": "/" + rel, "source_url": item["url"]}
    raise RuntimeError("生图接口没有返回图片")


def search_fallback_background(
    prompt: str,
    settings: dict,
    limit: int = 12,
    *,
    deps: ImageDeps,
) -> dict | None:
    """Download one web-search image as a fallback when AI generation fails."""
    cfg = settings.get("crawler") or {}
    if not cfg.get("enabled"):
        return None
    try:
        images = _search_images(deps, str(prompt or "")[:120], settings, limit)
    except Exception:
        images = []
    for image in images or []:
        for url in (image.get("url"), image.get("fallback_url"), image.get("thumbnail")):
            if not url:
                continue
            try:
                downloaded = _download_image(deps, url, f"search-{deps.slugify(str(prompt or 'scene'), 'scene')[:24]}")
                return {
                    "path": downloaded["path"],
                    "url": "/" + downloaded["path"],
                    "source_url": image.get("url") or url,
                    "title": image.get("title") or "",
                }
            except Exception:
                continue
    return None


def generate_scene_background(
    char: dict,
    scene_name: str,
    settings: dict,
    *,
    deps: ImageDeps,
) -> dict | None:
    """AI-generate a scene background for a character and save it immediately."""
    if not scene_name:
        return None
    prompt = (
        f"日系动画风格场景背景：{scene_name}。画面干净、无人物、无文字、无水印，"
        "电影感光影，细节丰富，适合作为角色对话背景。"
    )
    result = _generate_image(deps, prompt, settings, 90)
    rel = result.get("path") or ""
    if not rel:
        return None
    load_character = _need(deps, "load_character", "generate_scene_background")
    save_character = _need(deps, "save_character", "generate_scene_background")
    derive_tags = _need(deps, "derive_background_tags", "generate_scene_background")
    lock = _need(deps, "character_lock", "generate_scene_background")
    slugify_fn = deps.slugify
    scene_id = f"bg_ai_{slugify_fn(scene_name, 'scene')}_{int(time.time() * 1000) % 1000000}"
    bg = {
        "id": scene_id,
        "name": scene_name,
        "image": rel,
        "source": "ai://imagegen",
        "source_type": "ai_generated",
        "tags": derive_tags({"id": scene_id, "name": scene_name, "tags": [scene_name, "AI"]}),
        "fit": "cover",
        "scale": 100,
        "posX": 50,
        "posY": 50,
        "auto": True,
    }
    with lock:
        fresh = load_character(char.get("id", "")) or char
        existing = find_background(fresh, scene_name)
        if existing:
            existing.update({"image": rel, "source": "ai://imagegen", "source_type": "ai_generated", "tags": derive_tags(existing)})
            scene_id = existing.get("id") or scene_id
            save_character(fresh)
        else:
            fresh.setdefault("backgrounds", []).append(bg)
            save_character(fresh)
    return {
        "scene": scene_id,
        "scene_name": scene_name,
        "scene_image_url": rel,
        "scene_source_url": "ai://imagegen",
        "scene_source_type": "ai_generated",
    }


def prepare_auto_scene(
    char: dict,
    scene_name: str,
    settings: dict,
    *,
    deps: ImageDeps,
    scene_cache: dict | None = None,
) -> dict | None:
    """Resolve a new scene: AI generation first (when AI mode is on), then crawl.

    AI mode (imagegen.character_enabled) allows the character to generate a
    scene image via the configured image API. If the call fails, unconfigured,
    the crawler/online image search is used as fallback. The external URL is
    returned immediately for the next rendered frame; the image is downloaded,
    renamed and appended to the character in a daemon thread.
    """
    if not scene_name:
        return None
    # Explicit scene searches should not be swallowed by a loose semantic
    # match ("海底图书馆" is not the same scene as "海滨傍晚"). Only exact
    # library matches win here; related matching is used by the proactive path.
    existing = find_background(char, scene_name)
    if existing:
        return {"scene": existing.get("id"), "scene_name": existing.get("name") or scene_name}

    img_cfg = settings.get("imagegen") or {}
    character_ai_on = bool(img_cfg.get("character_enabled", True))
    ai_ready = bool(img_cfg.get("enabled") and img_cfg.get("api_key") and img_cfg.get("base_url"))
    ai_failed = False
    if character_ai_on and ai_ready:
        try:
            generated = generate_scene_background(char, scene_name, settings, deps=deps)
            if generated:
                return generated
        except Exception as e:
            ai_failed = True
            (deps.logger or _default_logger)(f"[auto-scene] AI 生图失败，回退联网搜图：{e}")

    cfg = settings.get("crawler") or {}
    if not cfg.get("enabled") or not cfg.get("auto_scene", True):
        return None
    if scene_cache is not None:
        cache = scene_cache
    elif deps.scene_image_cache is not None:
        cache = deps.scene_image_cache
    else:
        cache = _SCENE_IMAGE_CACHE
    cache_key = scene_name.lower()
    cached = cache.get(cache_key)
    if cached and time.time() - cached[0] < _SCENE_CACHE_TTL:
        image = cached[1]
    else:
        try:
            images = _search_images(deps, f"{scene_name} 场景 背景", settings, 16)
        except Exception:
            images = []
        if not images:
            return None
        compact = re.sub(r"\s+", "", scene_name).lower()
        tokens = [t for t in re.split(r"\s+", scene_name) if len(t) >= 2]

        def relevance(candidate: dict) -> int:
            title = re.sub(r"\s+", "", str(candidate.get("title") or "")).lower()
            score = 0
            if compact and compact in title:
                score += 8
            for token in tokens:
                if token.lower() in title:
                    score += 3
            # Prefer source titles that retain season/weather/time modifiers.
            for word in ("冬", "雪", "秋", "夏", "春", "黄昏", "夜晚", "雨", "雾", "清晨", "海边"):
                if word in scene_name and word in title:
                    score += 2
            return score

        image = max(images, key=relevance)
        cache[cache_key] = (time.time(), image)
    preview = image.get("thumbnail") or image.get("url")
    download_url = image.get("url") or preview
    if not preview:
        return None
    slugify_fn = deps.slugify
    scene_id = f"auto_{slugify_fn(scene_name, 'scene')}_{int(time.time() * 1000) % 100000}"
    persist_scene_preview(
        char.get("id", "character"), scene_id, scene_name, preview, image.get("url") or preview, deps=deps
    )

    def archive() -> None:
        archive_scene_background(
            char.get("id", "character"),
            scene_name,
            download_url,
            image.get("fallback_url") or preview,
            image.get("url") or preview,
            deps=deps,
        )

    runner = deps.run_in_background
    if runner is not None:
        runner(archive)
    else:
        threading.Thread(target=archive, daemon=True).start()
    return {
        "scene": scene_id,
        "scene_name": scene_name,
        "scene_image_url": preview,
        "scene_source_url": image.get("url") or preview,
        "scene_source_type": "crawler_search",
        "scene_fallback": "search" if ai_failed else "",
    }


class ImageService:
    """Binder for :class:`ImageDeps`; holds the per-service scene image cache.

    The app can keep one instance (with ``static_dir=lambda: STATIC_DIR`` if
    it wants to honour later path overrides) so the cache and character lock
    wiring match the previous module-global behavior. Tests can construct a
    service with fake callables in :class:`ImageDeps` and exercise every flow
    without network access or real data writes.
    """

    def __init__(self, deps: ImageDeps) -> None:
        self.deps = deps
        self.scene_image_cache = deps.scene_image_cache if deps.scene_image_cache is not None else {}

    # Pure helpers ---------------------------------------------------------
    def imagegen_endpoint(self, base_url: str) -> str:
        return imagegen_endpoint(base_url)

    def scene_english_query(self, query: str) -> str:
        return scene_english_query(query)

    def parse_bing_image_page(self, page: str, query: str, limit: int, source_label: str = "Bing 图片") -> list[dict]:
        return parse_bing_image_page(page, query, limit, source_label)

    def find_background(self, char: dict, name: str) -> dict | None:
        return find_background(char, name)

    def find_related_background(self, char: dict, name: str) -> dict | None:
        return find_related_background(char, name)

    # Search / download providers -----------------------------------------
    def assist_image_search(self, topic: str, site_type: str = "general", limit: int = 9, settings: dict | None = None) -> dict:
        return assist_image_search(
            topic, site_type, limit, settings, static_dir=_static_dir(self.deps), crawler=self.deps.crawler
        )

    def bing_image_search(self, query: str, settings: dict, limit: int = 8) -> list[dict]:
        return bing_image_search(query, settings, limit)

    def so_image_search(self, query: str, limit: int = 20) -> list[dict]:
        return so_image_search(query, limit)

    def safebooru_image_search(self, query: str, limit: int = 12) -> list[dict]:
        return safebooru_image_search(query, limit)

    def image_search_results(self, query: str, settings: dict, limit: int = 30, source: str = "all") -> list[dict]:
        return _search_images(self.deps, query, settings, limit, source)

    def download_remote_image(self, image_url: str, prefix: str = "scene") -> dict:
        return _download_image(self.deps, image_url, prefix)

    # Background / scene ---------------------------------------------------
    def persist_scene_preview(self, character_id: str, scene_id: str, scene_name: str, preview_url: str, source_url: str) -> None:
        return persist_scene_preview(character_id, scene_id, scene_name, preview_url, source_url, deps=self.deps)

    def archive_scene_background(self, character_id: str, scene_name: str, image_url: str, fallback_url: str, source_url: str) -> None:
        return archive_scene_background(character_id, scene_name, image_url, fallback_url, source_url, deps=self.deps)

    def generate_ai_image(self, prompt: str, settings: dict | None = None, timeout: int = 120) -> dict:
        return _generate_image(self.deps, prompt, settings, timeout)

    def search_fallback_background(self, prompt: str, settings: dict, limit: int = 12) -> dict | None:
        return search_fallback_background(prompt, settings, limit, deps=self.deps)

    def generate_scene_background(self, char: dict, scene_name: str, settings: dict) -> dict | None:
        return generate_scene_background(char, scene_name, settings, deps=self.deps)

    def prepare_auto_scene(self, char: dict, scene_name: str, settings: dict) -> dict | None:
        return prepare_auto_scene(char, scene_name, settings, deps=self.deps, scene_cache=self.scene_image_cache)
