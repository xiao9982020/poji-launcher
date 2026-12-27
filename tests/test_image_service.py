"""Stdlib-only tests for ``poji.services.images``.

No real network calls and no writes to the repository's data/static dirs:
characters live in an in-memory fake store, downloaded files go to a
TemporaryDirectory, and every network operation is replaced with a fake.

Run from repository root:
    python -m unittest tests.test_image_service -v
"""
from __future__ import annotations

import ast
import copy
import secrets
import shutil
import sys
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poji.services import images  # noqa: E402


# --- shared fixtures ---------------------------------------------------------

def _make_tempdir() -> Path:
    """Create a temp dir under the repo copy.

    Using the repo root and a plain ``mkdir`` keeps the suite runnable in
    sandboxed environments where the OS temp dir is read-only or 0o700 dirs are
    not writable. The directory is always removed by the test cleanup and never
    touches data/ or static/.
    """
    base = ROOT / f"poji-img-test-{secrets.token_hex(4)}"
    base.mkdir()
    return base


def _cleanup_tempdir(base: Path) -> None:
    shutil.rmtree(base, ignore_errors=True)


@contextmanager
def _tempdir():
    base = _make_tempdir()
    try:
        yield str(base)
    finally:
        _cleanup_tempdir(base)


def _settings(imagegen=None, crawler=None):
    return {
        "imagegen": {
            "enabled": False,
            "character_enabled": True,
            "base_url": "",
            "api_key": "",
            "model": "gpt-image-1",
            **(imagegen or {}),
        },
        "crawler": {
            "enabled": False,
            "license_filter": True,
            "auto_scene": True,
            **(crawler or {}),
        },
    }


def _ready_ai_settings(**overrides):
    imagegen = {
        "enabled": True,
        "character_enabled": True,
        "api_key": "sk-test",
        "base_url": "https://img.example.com/v1",
    }
    imagegen.update(overrides)
    return _settings(imagegen=imagegen)


def _crawler_settings(**overrides):
    crawler = {"enabled": True, "license_filter": True, "auto_scene": True}
    crawler.update(overrides)
    return _settings(crawler=crawler)


def _character(cid="xia", backgrounds=None):
    return {"id": cid, "name": "小夏", "backgrounds": copy.deepcopy(backgrounds or [])}


def _derive_tags(bg: dict) -> list[str]:
    """Deterministic in-memory stand-in for characters.derive_background_tags."""
    tags = []
    for raw in (bg.get("tags") or []):
        text = str(raw or "").strip()
        if text and text not in tags:
            tags.append(text[:20])
    name = str(bg.get("name") or "")
    if name and name not in tags:
        tags.append(name[:20])
    source_type = str(bg.get("source_type") or "")
    if source_type and source_type not in tags:
        tags.append(source_type)
    return tags[:12]


class FakeStore:
    """In-memory replacement for load_character/save_character callbacks."""

    def __init__(self, chars=None):
        self.chars = {cid: copy.deepcopy(char) for cid, char in (chars or {}).items()}
        self.loads = []
        self.saves = []

    def load(self, cid):
        self.loads.append(cid)
        char = self.chars.get(cid)
        return copy.deepcopy(char) if char is not None else None

    def save(self, char):
        cid = str(char.get("id") or "character")
        char["id"] = cid
        self.chars[cid] = copy.deepcopy(char)
        self.saves.append(copy.deepcopy(char))
        return char


class RecordingLock:
    def __init__(self):
        self.entered = 0
        self.exited = 0

    def __enter__(self):
        self.entered += 1

    def __exit__(self, *exc):
        self.exited += 1
        return False


class FakeResponse:
    def __init__(self, body=b"", content_type="image/png"):
        self._body = body
        self.headers = {"Content-Type": content_type}

    def read(self, limit=-1):
        if limit is None or limit < 0:
            return self._body
        return self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ServiceTestCase(unittest.TestCase):
    """Provides a temp static dir, a fake store and a default ImageDeps."""

    def setUp(self):
        self._tmp_path = _make_tempdir()
        self.addCleanup(_cleanup_tempdir, self._tmp_path)
        self.static_dir = self._tmp_path / "static"
        self.saved_data_urls = []
        self.logs = []

    def _save_data_url(self, data_url, subdir="uploads", name_hint=""):
        self.saved_data_urls.append((data_url, subdir, name_hint))
        rel = f"assets/{subdir}/ai-test.png"
        dest = self.static_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"decoded-image")
        return rel

    def deps(self, store, **overrides):
        values = {
            "static_dir": self.static_dir,
            "load_settings": lambda: copy.deepcopy(_settings()),
            "load_character": store.load,
            "save_character": store.save,
            "save_data_url": self._save_data_url,
            "derive_background_tags": _derive_tags,
            "character_lock": threading.Lock(),
            "run_in_background": lambda fn: fn(),
            "logger": self.logs.append,
        }
        values.update(overrides)
        return images.ImageDeps(**values)


# --- pure helpers ------------------------------------------------------------

class ImagegenEndpointTests(unittest.TestCase):
    def test_base_and_full_endpoint(self):
        self.assertEqual(
            images.imagegen_endpoint("https://token.sensenova.cn/v1"),
            "https://token.sensenova.cn/v1/images/generations",
        )
        self.assertEqual(
            images.imagegen_endpoint("https://token.sensenova.cn/v1/images/generations"),
            "https://token.sensenova.cn/v1/images/generations",
        )
        self.assertEqual(
            images.imagegen_endpoint("https://api.openai.com/v1/images/"),
            "https://api.openai.com/v1/images/generations",
        )
        self.assertEqual(images.imagegen_endpoint(""), "")
        self.assertEqual(
            images.imagegen_endpoint("  https://api.openai.com/v1/images/  "),
            "https://api.openai.com/v1/images/generations",
        )

    def test_config_error_hierarchy(self):
        self.assertTrue(issubclass(images.ImagegenConfigError, ValueError))
        with self.assertRaises(ValueError) as ctx:
            raise images.ImagegenConfigError("还没有开启生图 API")
        self.assertEqual(str(ctx.exception), "还没有开启生图 API")


class SceneEnglishQueryTests(unittest.TestCase):
    def test_translates_known_scene_words(self):
        self.assertEqual(images.scene_english_query("雨夜街道"), "anime scenery rainy night street")
        self.assertEqual(images.scene_english_query("海边"), "anime scenery seaside")
        self.assertEqual(images.scene_english_query("公园"), "anime scenery park")
        self.assertEqual(images.scene_english_query("樱花"), "anime scenery cherry blossom")
        self.assertEqual(images.scene_english_query("背景 樱花"), "anime scenery cherry blossom")

    def test_keeps_existing_anime_marker_and_falls_back(self):
        self.assertEqual(images.scene_english_query("anime park"), "anime park")
        self.assertEqual(images.scene_english_query("Anime 公园"), "Anime park")
        self.assertEqual(images.scene_english_query(""), "anime scenery background")
        self.assertEqual(images.scene_english_query("场景"), "anime scenery background")

    def test_truncates_to_120_chars(self):
        result = images.scene_english_query("a" * 200)
        self.assertEqual(len(result), 120)
        self.assertTrue(result.startswith("anime scenery "))


class ParseBingImagePageTests(unittest.TestCase):
    @staticmethod
    def _sample_page():
        entries = [
            r'murl&quot;:&quot;https://img.example.com/a.jpg?x=1&amp;y=2&quot;,&quot;turl&quot;:&quot;https:\/\/th.bing.com\/a.jpg&quot;',
            # Duplicate murl must be skipped.
            r'murl&quot;:&quot;https://img.example.com/a.jpg?x=1&amp;y=2&quot;,&quot;turl&quot;:&quot;https:\/\/th.bing.com\/a.jpg&quot;',
            # Non-http(s) murl must be skipped.
            r'murl&quot;:&quot;ftp://bad.example.com/x.jpg&quot;,&quot;turl&quot;:&quot;https:\/\/th.bing.com\/x.jpg&quot;',
            # Empty thumbnail falls back to the image URL.
            r'murl&quot;:&quot;https://img.example.com/b.jpg&quot;,&quot;turl&quot;:&quot;&quot;',
            r'murl&quot;:&quot;https://img.example.com/c.jpg&quot;,&quot;turl&quot;:&quot;https:\/\/th.bing.com\/c.jpg&quot;',
        ]
        return "<html>" + "".join(f"<div>{entry}</div>" for entry in entries) + "</html>"

    def test_parses_unescapes_filters_and_dedupes(self):
        found = images.parse_bing_image_page(self._sample_page(), "雨夜街道", 10)
        self.assertEqual(len(found), 3)
        self.assertEqual(found[0], {
            "url": "https://img.example.com/a.jpg?x=1&y=2",
            "thumbnail": "https://th.bing.com/a.jpg",
            "fallback_url": "https://th.bing.com/a.jpg",
            "title": "雨夜街道 · Bing 图片",
            "source": "Bing 图片",
        })
        self.assertEqual(found[1]["url"], "https://img.example.com/b.jpg")
        self.assertEqual(found[1]["thumbnail"], "https://img.example.com/b.jpg")
        self.assertEqual(found[1]["fallback_url"], "https://img.example.com/b.jpg")
        self.assertEqual(found[2]["thumbnail"], "https://th.bing.com/c.jpg")
        self.assertEqual(found[2]["fallback_url"], "https://th.bing.com/c.jpg")

    def test_source_label_and_title_truncation(self):
        found = images.parse_bing_image_page(self._sample_page(), "雨夜街道", 10, source_label="测试源")
        self.assertEqual(found[0]["source"], "测试源")
        self.assertEqual(found[0]["title"], "雨夜街道 · 测试源")

        found = images.parse_bing_image_page(self._sample_page(), "q" * 100, 10)
        self.assertEqual(len(found[0]["title"]), 80)

    def test_limit_is_clamped(self):
        page = self._sample_page()
        self.assertEqual(len(images.parse_bing_image_page(page, "雨夜街道", 1)), 1)
        self.assertEqual(len(images.parse_bing_image_page(page, "雨夜街道", 0)), 1)

        many = "".join(
            f'murl&quot;:&quot;https://e.example.com/{i}.jpg&quot;,&quot;turl&quot;:&quot;https://t.example.com/{i}.jpg&quot;'
            for i in range(25)
        )
        self.assertEqual(len(images.parse_bing_image_page(many, "rain", 100)), 20)
        self.assertEqual(len(images.parse_bing_image_page(many, "rain", 5)), 5)

    def test_empty_page(self):
        self.assertEqual(images.parse_bing_image_page("", "雨夜街道", 10), [])
        self.assertEqual(images.parse_bing_image_page("<html>no hits</html>", "雨夜街道", 10), [])


class FindBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.char = {"backgrounds": [
            {"id": "room", "name": "窗边房间", "tags": ["房间", "窗边", "室内"]},
            {"id": "seaside", "name": "海滨傍晚", "tags": ["海边", "黄昏"]},
            "not-a-dict",
        ]}

    def test_exact_name_id_and_tag_matches(self):
        self.assertIs(images.find_background(self.char, "窗边房间"), self.char["backgrounds"][0])
        self.assertIs(images.find_background(self.char, "room"), self.char["backgrounds"][0])
        self.assertIs(images.find_background(self.char, "ROOM"), self.char["backgrounds"][0])
        self.assertIs(images.find_background(self.char, "室内"), self.char["backgrounds"][0])
        self.assertIs(images.find_background(self.char, "海边"), self.char["backgrounds"][1])
        self.assertIs(images.find_background(self.char, "窗边"), self.char["backgrounds"][0])

    def test_whitespace_and_missing_values(self):
        self.assertIs(images.find_background(self.char, " 窗边 房间 "), self.char["backgrounds"][0])
        self.assertIsNone(images.find_background(self.char, ""))
        self.assertIsNone(images.find_background(self.char, "   "))
        self.assertIsNone(images.find_background({}, "窗边房间"))
        self.assertIsNone(images.find_background({"backgrounds": []}, "窗边房间"))

    def test_specific_request_is_not_swallowed_by_generic_tag(self):
        # "冬天的海边" must not resolve to an existing "海边" background.
        self.assertIsNone(images.find_background(self.char, "冬天的海边"))
        self.assertIsNone(images.find_background(self.char, "雨夜街道"))

    def test_related_background_groups(self):
        char = {"backgrounds": [
            {"id": "rain", "name": "雨天窗边"},
            {"id": "seaside", "name": "海滨傍晚"},
            {"id": "park", "name": "公园长椅"},
            {"id": "night", "name": "夜色天台"},
            {"id": "school", "name": "旧校舍"},
        ]}
        self.assertIs(images.find_related_background(char, "雨夜街道"), char["backgrounds"][0])
        self.assertIs(images.find_related_background(char, "海边"), char["backgrounds"][1])
        self.assertIs(images.find_related_background(char, "秋日公园"), char["backgrounds"][2])
        self.assertIs(images.find_related_background(char, "月夜"), char["backgrounds"][3])
        self.assertIs(images.find_related_background(char, "学校"), char["backgrounds"][4])
        self.assertIsNone(images.find_related_background(char, "图书馆"))
        self.assertIsNone(images.find_related_background(char, ""))
        self.assertIsNone(images.find_related_background({"backgrounds": []}, "雨夜街道"))


# --- search / download providers --------------------------------------------

class ImageSearchResultsTests(unittest.TestCase):
    def setUp(self):
        self.settings = _settings()
        self.calls = []

    def test_aggregates_cleans_query_dedupes_and_caps(self):
        so_items = [
            {"url": "https://so.example.com/1.jpg", "title": "so1"},
            {"url": "https://so.example.com/dup.jpg", "title": "so-dup"},
        ]
        bing_items = [
            {"url": "https://bing.example.com/1.jpg", "title": "bing1"},
            {"url": "https://so.example.com/1.jpg", "title": "duplicate"},
        ]
        safe_items = [{"url": "https://safe.example.com/1.jpg", "title": "safe1"}]

        def fake_so(query, limit=20):
            self.calls.append(("so", query, limit))
            return so_items

        def fake_bing(query, settings, limit=8):
            self.calls.append(("bing", query, limit))
            return bing_items

        def fake_safe(query, limit=12):
            self.calls.append(("safebooru", query, limit))
            return safe_items

        with mock.patch.object(images, "so_image_search", side_effect=fake_so), \
                mock.patch.object(images, "bing_image_search", side_effect=fake_bing), \
                mock.patch.object(images, "safebooru_image_search", side_effect=fake_safe):
            result = images.image_search_results("雨夜街道 场景 背景", self.settings, limit=5)

        self.assertEqual(
            [item["url"] for item in result],
            [
                "https://so.example.com/1.jpg",
                "https://so.example.com/dup.jpg",
                "https://bing.example.com/1.jpg",
                "https://safe.example.com/1.jpg",
            ],
        )
        self.assertEqual(self.calls, [
            ("so", "雨夜街道", 5),
            ("bing", "雨夜街道 场景 背景", 5),
            ("safebooru", "雨夜街道 场景 背景", 5),
        ])

    def test_limit_bounds_and_early_cap(self):
        calls = []

        def fake_so(query, limit=20):
            calls.append(("so", limit))
            return [{"url": "https://so.example.com/1.jpg"}, {"url": "https://so.example.com/2.jpg"}]

        def fake_bing(query, settings, limit=8):
            calls.append(("bing", limit))
            return []

        def fake_safe(query, limit=12):
            calls.append(("safebooru", limit))
            return []

        with mock.patch.object(images, "so_image_search", side_effect=fake_so), \
                mock.patch.object(images, "bing_image_search", side_effect=fake_bing), \
                mock.patch.object(images, "safebooru_image_search", side_effect=fake_safe):
            result = images.image_search_results("rain", self.settings, limit=2)
            self.assertEqual([item["url"] for item in result], ["https://so.example.com/1.jpg", "https://so.example.com/2.jpg"])
            # The aggregator returns as soon as the cap is reached, so Bing and
            # Safebooru are never queried for this limit.
            self.assertEqual(calls, [("so", 2)])
            calls.clear()
            images.image_search_results("rain", self.settings, limit=100)
            self.assertEqual(calls, [("so", 45), ("bing", 24), ("safebooru", 20)])

    def test_source_filter_and_provider_errors(self):
        self.calls = []

        def fake_so(query, limit=20):
            self.calls.append("so")
            raise RuntimeError("360 down")

        def fake_bing(query, settings, limit=8):
            self.calls.append("bing")
            return [{"url": "https://bing.example.com/1.jpg"}]

        def fake_safe(query, limit=12):
            self.calls.append("safebooru")
            return [{"url": "https://safe.example.com/1.jpg"}]

        with mock.patch.object(images, "so_image_search", side_effect=fake_so), \
                mock.patch.object(images, "bing_image_search", side_effect=fake_bing), \
                mock.patch.object(images, "safebooru_image_search", side_effect=fake_safe):
            result = images.image_search_results("rain", self.settings, source="bing")
            self.assertEqual([item["url"] for item in result], ["https://bing.example.com/1.jpg"])
            self.assertEqual(self.calls, ["bing"])

            self.calls.clear()
            result = images.image_search_results("rain", self.settings, source="all")
            self.assertEqual([item["url"] for item in result], ["https://bing.example.com/1.jpg", "https://safe.example.com/1.jpg"])
            self.assertEqual(self.calls, ["so", "bing", "safebooru"])

            self.calls.clear()
            self.assertEqual(images.image_search_results("rain", self.settings, source="unknown"), [])
            self.assertEqual(self.calls, [])

    def test_empty_query_uses_scenery_default(self):
        seen = []

        def fake_so(query, limit=20):
            seen.append(query)
            return []

        with mock.patch.object(images, "so_image_search", side_effect=fake_so), \
                mock.patch.object(images, "bing_image_search", return_value=[]), \
                mock.patch.object(images, "safebooru_image_search", return_value=[]):
            self.assertEqual(images.image_search_results("", self.settings, source="360"), [])
        self.assertEqual(seen, ["scenery"])


class AssistImageSearchTests(unittest.TestCase):
    def test_forwards_to_crawler_with_asset_dir_and_limits(self):
        calls = []

        class FakeCrawler:
            @staticmethod
            def crawl_images(topic, site_type="general", limit=9, asset_dir=None,
                             asset_url_prefix="/assets/assist", license_filter=False):
                calls.append({
                    "topic": topic, "site_type": site_type, "limit": limit,
                    "asset_dir": asset_dir, "asset_url_prefix": asset_url_prefix,
                    "license_filter": license_filter,
                })
                return {"topic": topic, "images": [{"url": "https://x.example.com/1.jpg"}]}

        with _tempdir() as tmp:
            result = images.assist_image_search(
                "雨夜街道", "anime", 99, {"crawler": {"license_filter": True}},
                static_dir=tmp, crawler=FakeCrawler,
            )
            expected_asset_dir = str(Path(tmp) / "assets" / "assist")

        self.assertEqual(result, {"topic": "雨夜街道", "images": [{"url": "https://x.example.com/1.jpg"}]})
        self.assertEqual(calls, [{
            "topic": "雨夜街道", "site_type": "anime", "limit": 12,
            "asset_dir": expected_asset_dir, "asset_url_prefix": "/assets/assist",
            "license_filter": True,
        }])

    def test_limit_clamp_defaults_and_callable_static_dir(self):
        calls = []

        class FakeCrawler:
            @staticmethod
            def crawl_images(topic, site_type="general", limit=9, asset_dir=None,
                             asset_url_prefix="/assets/assist", license_filter=False):
                calls.append((topic, site_type, limit, asset_dir, license_filter))
                return {}

        with _tempdir() as tmp:
            images.assist_image_search("topic", static_dir=lambda: tmp, crawler=FakeCrawler)
            images.assist_image_search("topic", limit=0, settings=None, static_dir=tmp, crawler=FakeCrawler)
            images.assist_image_search("topic", limit="bad", settings={}, static_dir=tmp, crawler=FakeCrawler)

        expected_dir = str(Path(tmp) / "assets" / "assist")
        self.assertEqual(calls, [
            ("topic", "general", 9, expected_dir, False),
            ("topic", "general", 9, expected_dir, False),
            ("topic", "general", 9, expected_dir, False),
        ])


class DownloadRemoteImageTests(unittest.TestCase):
    def test_rejects_non_http_urls_without_network(self):
        calls = []

        def fake_urlopen(req, timeout=30):
            calls.append(req)
            return FakeResponse(b"x", "image/png")

        for url in ("ftp://example.com/a.jpg", "file:///c:/a.jpg", "javascript:alert(1)", ""):
            with self.subTest(url=url):
                with _tempdir() as tmp:
                    with self.assertRaises(ValueError) as ctx:
                        images.download_remote_image(url, static_dir=tmp, urlopen=fake_urlopen)
                self.assertIn("http/https", str(ctx.exception))
        self.assertEqual(calls, [])

    def test_downloads_image_into_static_dir_with_referer(self):
        cases = [
            ("https://image.so.com/pic.jpg", "https://image.so.com/"),
            ("https://safebooru.org/pic.png", "https://safebooru.org/"),
            ("https://cdn.example.com/pic.webp", "https://www.bing.com/"),
        ]
        with _tempdir() as tmp:
            for url, expected_referer in cases:
                with self.subTest(url=url):
                    captured = []

                    def fake_urlopen(req, timeout=30, _captured=captured):
                        _captured.append((req, timeout))
                        return FakeResponse(b"\x89PNG\r\n\x1a\nDATA", "image/png; charset=binary")

                    result = images.download_remote_image(url, "avatar", static_dir=lambda: tmp, urlopen=fake_urlopen)
                    self.assertEqual(result["source_url"], url)
                    self.assertEqual(result["content_type"], "image/png; charset=binary")
                    self.assertRegex(result["path"], r"^assets/backgrounds/avatar-\d+-[0-9a-f]{6}\.png$")
                    saved = Path(tmp) / result["path"]
                    self.assertEqual(saved.read_bytes(), b"\x89PNG\r\n\x1a\nDATA")
                    req, timeout = captured[0]
                    self.assertEqual(timeout, 30)
                    self.assertEqual(req.get_header("Referer"), expected_referer)
                    self.assertIn("Chrome/131", req.get_header("User-agent") or req.get_header("User-Agent"))

    def test_rejects_non_image_content_type(self):
        with _tempdir() as tmp:
            def fake_urlopen(req, timeout=30):
                return FakeResponse(b"<html></html>", "text/html; charset=utf-8")

            with self.assertRaises(ValueError) as ctx:
                images.download_remote_image("https://cdn.example.com/page", static_dir=tmp, urlopen=fake_urlopen)
            self.assertEqual(str(ctx.exception), "URL 返回的不是图片")
            self.assertEqual(list(Path(tmp).rglob("*")), [])

    def test_rejects_oversized_image(self):
        with _tempdir() as tmp:
            def fake_urlopen(req, timeout=30):
                return FakeResponse(b"x" * (16 * 1024 * 1024 + 1), "image/png")

            with self.assertRaises(ValueError) as ctx:
                images.download_remote_image("https://cdn.example.com/big.png", static_dir=tmp, urlopen=fake_urlopen)
            self.assertEqual(str(ctx.exception), "图片超过 16MB")
            self.assertEqual(list(Path(tmp).rglob("*.png")), [])


# --- image generation --------------------------------------------------------

class GenerateAiImageTests(ServiceTestCase):
    def test_missing_configuration_raises_imagegen_config_error(self):
        store = FakeStore()

        def must_not_call(*args, **kwargs):
            self.fail("http_json must not be called when imagegen is not configured")

        deps = self.deps(store, http_json=must_not_call)
        cases = [
            (_settings(), "还没有开启生图 API"),
            (_settings(imagegen={"enabled": True, "api_key": ""}), "还没有开启生图 API"),
            (_ready_ai_settings(base_url=""), "缺少生图 Base URL"),
        ]
        for settings, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(images.ImagegenConfigError) as ctx:
                    images.generate_ai_image("雨夜街道", settings, deps=deps)
                self.assertEqual(str(ctx.exception), expected)

    def test_empty_prompt_raises_value_error(self):
        deps = self.deps(FakeStore(), http_json=lambda *a, **k: self.fail("must not call http_json"))
        with self.assertRaises(ValueError) as ctx:
            images.generate_ai_image("   ", _ready_ai_settings(), deps=deps)
        self.assertEqual(str(ctx.exception), "缺少生图提示词")

    def test_loads_settings_when_omitted_or_falsy(self):
        load_calls = []

        def fake_load_settings():
            load_calls.append(True)
            return _ready_ai_settings()

        def fake_http(url, payload=None, headers=None, timeout=45):
            return 200, {"data": [{"b64_json": "QUJD"}]}

        store = FakeStore()
        deps = self.deps(store, load_settings=fake_load_settings, http_json=fake_http)
        for supplied in (None, {}):
            with self.subTest(supplied=supplied):
                result = images.generate_ai_image("雨夜街道", supplied, deps=deps)
                self.assertEqual(result, {"path": "assets/backgrounds/ai-test.png", "url": "/assets/backgrounds/ai-test.png"})
        self.assertEqual(len(load_calls), 2)

    def test_b64_success_payload_and_save(self):
        captured = []

        def fake_http(url, payload=None, headers=None, timeout=45):
            captured.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
            return 200, {"data": [{"b64_json": "QUJD"}]}

        deps = self.deps(FakeStore(), http_json=fake_http)
        result = images.generate_ai_image("  雨夜街道  ", _ready_ai_settings(), timeout=77, deps=deps)

        self.assertEqual(result, {"path": "assets/backgrounds/ai-test.png", "url": "/assets/backgrounds/ai-test.png"})
        self.assertEqual(len(captured), 1)
        call = captured[0]
        self.assertEqual(call["url"], "https://img.example.com/v1/images/generations")
        self.assertEqual(call["headers"], {"Authorization": "Bearer sk-test"})
        self.assertEqual(call["timeout"], 77)
        self.assertEqual(call["payload"], {
            "model": "gpt-image-1",
            "prompt": "雨夜街道",
            "n": 1,
            "size": "1024x1024",
            "response_format": "b64_json",
        })
        self.assertEqual(self.saved_data_urls, [("data:image/png;base64,QUJD", "backgrounds", "ai-background")])
        self.assertTrue((self.static_dir / "assets/backgrounds/ai-test.png").is_file())

    def test_full_endpoint_and_custom_model_are_used_as_is(self):
        captured = []

        def fake_http(url, payload=None, headers=None, timeout=45):
            captured.append((url, payload))
            return 200, {"data": [{"b64_json": "QUJD"}]}

        deps = self.deps(FakeStore(), http_json=fake_http)
        settings = _ready_ai_settings(
            base_url="https://img.example.com/v1/images/generations", model="custom-image-model",
        )
        images.generate_ai_image("雨夜街道", settings, deps=deps)
        self.assertEqual(captured[0][0], "https://img.example.com/v1/images/generations")
        self.assertEqual(captured[0][1]["model"], "custom-image-model")

    def test_retries_without_response_format_on_400(self):
        payloads = []

        def fake_http(url, payload=None, headers=None, timeout=45):
            payloads.append(copy.deepcopy(payload))
            if len(payloads) == 1:
                return 400, {"error": {"message": "response_format unsupported"}}
            return 200, {"data": [{"b64_json": "QUJD"}]}

        deps = self.deps(FakeStore(), http_json=fake_http)
        result = images.generate_ai_image("雨夜街道", _ready_ai_settings(), timeout=33, deps=deps)

        self.assertEqual(result["path"], "assets/backgrounds/ai-test.png")
        self.assertEqual(len(payloads), 2)
        self.assertIn("response_format", payloads[0])
        self.assertNotIn("response_format", payloads[1])
        self.assertEqual(
            {k: v for k, v in payloads[0].items() if k != "response_format"},
            payloads[1],
        )

    def test_http_errors_raise_runtime_error_with_message(self):
        cases = [
            ("https://img.example.com/v1/images/generations", (500, {"error": {"message": "server exploded"}}), "server exploded"),
            ("https://img.example.com/v1/images/generations", (502, {"error": "gateway bad"}), "gateway bad"),
            ("https://img.example.com/v1/images/generations", (503, {}), "生图失败（HTTP 503）"),
            ("https://img.example.com/v1/images/generations", (401, {"detail": "nope"}), "生图失败（HTTP 401）"),
        ]
        for url, response, expected in cases:
            with self.subTest(expected=expected):
                deps = self.deps(FakeStore(), http_json=lambda *a, _response=response, **k: _response)
                with self.assertRaises(RuntimeError) as ctx:
                    images.generate_ai_image("雨夜街道", _ready_ai_settings(), deps=deps)
                self.assertEqual(str(ctx.exception), expected)

    def test_url_result_is_downloaded_into_static_dir(self):
        captured = []

        def fake_http(url, payload=None, headers=None, timeout=45):
            return 200, {"data": [{"url": "https://cdn.example.com/ai.png"}]}

        def fake_urlopen(url, timeout=60):
            captured.append((url, timeout))
            return FakeResponse(b"AIPNG", "image/png")

        deps = self.deps(FakeStore(), http_json=fake_http, urlopen=fake_urlopen)
        result = images.generate_ai_image("雨夜街道", _ready_ai_settings(), deps=deps)

        self.assertEqual(set(result), {"path", "url", "source_url"})
        self.assertRegex(result["path"], r"^assets/backgrounds/ai-\d+-[0-9a-f]{6}\.png$")
        self.assertEqual(result["url"], "/" + result["path"])
        self.assertEqual(result["source_url"], "https://cdn.example.com/ai.png")
        self.assertEqual((self.static_dir / result["path"]).read_bytes(), b"AIPNG")
        self.assertEqual(captured, [("https://cdn.example.com/ai.png", 60)])

    def test_missing_image_raises_runtime_error(self):
        for data in ({"data": [{}]}, {"data": []}, {}):
            with self.subTest(data=data):
                deps = self.deps(FakeStore(), http_json=lambda *a, _data=data, **k: (200, _data))
                with self.assertRaises(RuntimeError) as ctx:
                    images.generate_ai_image("雨夜街道", _ready_ai_settings(), deps=deps)
                self.assertEqual(str(ctx.exception), "生图接口没有返回图片")


# --- fallback search ---------------------------------------------------------

class SearchFallbackBackgroundTests(ServiceTestCase):
    def test_disabled_crawler_returns_none_without_network(self):
        deps = self.deps(
            FakeStore(),
            search_results=lambda *a, **k: self.fail("search must not be called"),
            download_image=lambda *a, **k: self.fail("download must not be called"),
        )
        self.assertIsNone(images.search_fallback_background("rainy night", _settings(), deps=deps))

    def test_tries_candidates_until_download_succeeds(self):
        settings = _crawler_settings()
        image_list = [
            {"url": "https://a.example.com/1.jpg", "fallback_url": "https://a.example.com/1-fb.jpg",
             "thumbnail": "https://a.example.com/1-th.jpg", "title": "图1"},
            {"url": "https://b.example.com/2.jpg", "fallback_url": "https://b.example.com/2-fb.jpg",
             "thumbnail": "https://b.example.com/2-th.jpg", "title": "图2"},
        ]
        search_calls = []

        def fake_search(query, settings_arg, limit=30, source="all"):
            search_calls.append((query, settings_arg, limit, source))
            return image_list

        download_calls = []

        def fake_download(url, prefix="scene"):
            download_calls.append((url, prefix))
            if "1-th" not in url:
                raise ValueError("candidate failed")
            return {"path": "assets/backgrounds/search-rainy-night.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(FakeStore(), search_results=fake_search, download_image=fake_download)
        result = images.search_fallback_background("rainy night", settings, 7, deps=deps)

        self.assertEqual(result, {
            "path": "assets/backgrounds/search-rainy-night.png",
            "url": "/assets/backgrounds/search-rainy-night.png",
            "source_url": "https://a.example.com/1.jpg",
            "title": "图1",
        })
        self.assertEqual(search_calls, [("rainy night", settings, 7, "all")])
        self.assertEqual(download_calls, [
            ("https://a.example.com/1.jpg", "search-rainy-night"),
            ("https://a.example.com/1-fb.jpg", "search-rainy-night"),
            ("https://a.example.com/1-th.jpg", "search-rainy-night"),
        ])

    def test_source_url_falls_back_to_downloaded_candidate(self):
        image_list = [{"url": None, "fallback_url": "https://a.example.com/fb.jpg",
                       "thumbnail": "https://a.example.com/th.jpg", "title": ""}]
        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            return {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(
            FakeStore(),
            search_results=lambda query, settings, limit=30, source="all": image_list,
            download_image=fake_download,
            slugify=lambda text, fallback="character": "slug",
        )
        result = images.search_fallback_background("x" * 200, _crawler_settings(), deps=deps)
        self.assertEqual(result["source_url"], "https://a.example.com/fb.jpg")
        self.assertEqual(result["title"], "")
        self.assertEqual(downloads, [("https://a.example.com/fb.jpg", "search-slug")])

    def test_search_error_or_empty_results_returns_none(self):
        def raising_search(query, settings, limit=30, source="all"):
            raise RuntimeError("search down")

        deps = self.deps(
            FakeStore(),
            search_results=raising_search,
            download_image=lambda *a, **k: self.fail("download must not be called"),
        )
        self.assertIsNone(images.search_fallback_background("rainy night", _crawler_settings(), deps=deps))

        deps = self.deps(
            FakeStore(),
            search_results=lambda query, settings, limit=30, source="all": [],
            download_image=lambda *a, **k: self.fail("download must not be called"),
        )
        self.assertIsNone(images.search_fallback_background("rainy night", _crawler_settings(), deps=deps))

    def test_long_prompt_is_truncated_before_search(self):
        seen = []

        def fake_search(query, settings, limit=30, source="all"):
            seen.append(query)
            return [{"url": "https://a.example.com/1.jpg", "fallback_url": None, "thumbnail": None, "title": "t"}]

        deps = self.deps(
            FakeStore(),
            search_results=fake_search,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
        )
        images.search_fallback_background("y" * 200, _crawler_settings(), deps=deps)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 120)


# --- background / scene persistence -----------------------------------------

class PersistScenePreviewTests(ServiceTestCase):
    def test_no_preview_is_noop_without_touching_store(self):
        deps = self.deps(
            FakeStore({"xia": _character()}),
            load_character=lambda cid: self.fail("load_character must not be called"),
            save_character=lambda char: self.fail("save_character must not be called"),
        )
        images.persist_scene_preview("xia", "auto_scene_1", "雨夜街道", "", "https://src.example.com/1.jpg", deps=deps)

    def test_new_scene_appends_exact_preview_shape(self):
        store = FakeStore({"xia": _character()})
        lock = RecordingLock()
        deps = self.deps(store, character_lock=lock)
        images.persist_scene_preview(
            "xia", "auto_scene_1", "雨夜街道", "https://preview.example.com/1.jpg",
            "https://source.example.com/1.jpg", deps=deps,
        )
        self.assertEqual(store.loads, ["xia"])
        self.assertEqual(len(store.saves), 1)
        self.assertEqual(lock.entered, 1)
        self.assertEqual(lock.exited, 1)
        char = store.chars["xia"]
        self.assertEqual(char["backgrounds"], [{
            "id": "auto_scene_1",
            "name": "雨夜街道",
            "image": "https://preview.example.com/1.jpg",
            "source": "https://source.example.com/1.jpg",
            "source_type": "crawler_preview",
            "tags": ["雨夜街道"],
            "fit": "cover",
            "scale": 100,
            "posX": 50,
            "posY": 50,
            "auto": True,
        }])

    def test_existing_scene_without_image_is_filled(self):
        store = FakeStore({"xia": _character(backgrounds=[
            {"id": "bg1", "name": "雨夜街道", "tags": ["old"], "fit": "cover"},
        ])})
        deps = self.deps(store)
        images.persist_scene_preview(
            "xia", "auto_scene_1", "雨夜街道", "https://preview.example.com/1.jpg",
            "https://source.example.com/1.jpg", deps=deps,
        )
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(len(store.chars["xia"]["backgrounds"]), 1)
        self.assertEqual(bg["image"], "https://preview.example.com/1.jpg")
        self.assertEqual(bg["source"], "https://source.example.com/1.jpg")
        self.assertEqual(bg["source_type"], "crawler_preview")
        self.assertEqual(bg["tags"], ["old", "雨夜街道", "crawler_preview"])
        self.assertEqual(bg["fit"], "cover")
        self.assertEqual(len(store.saves), 1)

    def test_existing_scene_with_image_keeps_image_but_refreshes_tags(self):
        store = FakeStore({"xia": _character(backgrounds=[
            {"id": "bg1", "name": "雨夜街道", "image": "assets/bg.jpg", "source": "old",
             "source_type": "crawler", "tags": ["old"]},
        ])})
        deps = self.deps(store)
        images.persist_scene_preview(
            "xia", "auto_scene_1", "雨夜街道", "https://preview.example.com/new.jpg",
            "https://source.example.com/new.jpg", deps=deps,
        )
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(bg["image"], "assets/bg.jpg")
        self.assertEqual(bg["source"], "old")
        self.assertEqual(bg["source_type"], "crawler")
        self.assertEqual(bg["tags"], ["old", "雨夜街道", "crawler"])
        self.assertEqual(len(store.saves), 1)

    def test_missing_character_is_noop(self):
        store = FakeStore()
        deps = self.deps(store)
        images.persist_scene_preview(
            "nobody", "auto_scene_1", "雨夜街道", "https://preview.example.com/1.jpg",
            "https://source.example.com/1.jpg", deps=deps,
        )
        self.assertEqual(store.saves, [])


class ArchiveSceneBackgroundTests(ServiceTestCase):
    def test_new_scene_archives_first_successful_candidate(self):
        store = FakeStore({"xia": _character()})
        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            if url == "https://a.example.com/1.jpg":
                raise ValueError("bad first candidate")
            return {"path": "assets/backgrounds/xia-scene-1-abc.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(store, download_image=fake_download)
        images.archive_scene_background(
            "xia", "雨夜街道", "https://a.example.com/1.jpg", "https://a.example.com/1-fb.jpg",
            "https://a.example.com/1.jpg", deps=deps,
        )

        self.assertEqual(downloads, [
            ("https://a.example.com/1.jpg", "xia-scene"),
            ("https://a.example.com/1-fb.jpg", "xia-scene"),
        ])
        self.assertEqual(len(store.saves), 1)
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertRegex(bg["id"], r"^auto_scene_\d+$")
        self.assertEqual(bg["name"], "雨夜街道")
        self.assertEqual(bg["image"], "assets/backgrounds/xia-scene-1-abc.png")
        self.assertEqual(bg["source"], "https://a.example.com/1.jpg")
        self.assertEqual(bg["source_type"], "crawler")
        self.assertEqual(bg["tags"], ["雨夜街道"])
        self.assertEqual(bg["fit"], "cover")
        self.assertEqual(bg["scale"], 100)
        self.assertEqual(bg["posX"], 50)
        self.assertEqual(bg["posY"], 50)
        self.assertTrue(bg["auto"])

    def test_existing_preview_background_is_upgraded_to_local_file(self):
        store = FakeStore({"xia": _character(backgrounds=[
            {"id": "bg1", "name": "雨夜街道", "image": "https://preview.example.com/1.jpg",
             "source": "https://old.example.com/1.jpg", "source_type": "crawler_preview",
             "tags": ["雨夜街道"], "fit": "cover", "scale": 100, "posX": 50, "posY": 50, "auto": True},
        ])})
        deps = self.deps(
            store,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/local.png", "source_url": url, "content_type": "image/png"},
        )
        images.archive_scene_background(
            "xia", "雨夜街道", "https://a.example.com/1.jpg", "", "https://a.example.com/1.jpg", deps=deps,
        )
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(len(store.chars["xia"]["backgrounds"]), 1)
        self.assertEqual(bg["image"], "assets/backgrounds/local.png")
        self.assertEqual(bg["source"], "https://a.example.com/1.jpg")
        self.assertEqual(bg["source_type"], "crawler")
        self.assertEqual(bg["tags"], ["雨夜街道", "crawler"])
        self.assertEqual(len(store.saves), 1)

    def test_existing_local_background_is_not_overwritten(self):
        store = FakeStore({"xia": _character(backgrounds=[
            {"id": "bg1", "name": "雨夜街道", "image": "assets/local.png", "source": "old",
             "source_type": "crawler", "tags": ["old"]},
        ])})
        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            return {"path": "assets/backgrounds/new.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(store, download_image=fake_download)
        images.archive_scene_background(
            "xia", "雨夜街道", "https://a.example.com/1.jpg", "", "https://a.example.com/1.jpg", deps=deps,
        )
        self.assertEqual(downloads, [("https://a.example.com/1.jpg", "xia-scene")])
        self.assertEqual(store.saves, [])
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(bg["image"], "assets/local.png")
        self.assertEqual(bg["tags"], ["old"])

    def test_all_downloads_failing_is_quiet_noop(self):
        store = FakeStore({"xia": _character()})
        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            raise ValueError("blocked")

        deps = self.deps(store, download_image=fake_download)
        images.archive_scene_background(
            "xia", "雨夜街道", "https://a.example.com/1.jpg", "https://a.example.com/1-fb.jpg",
            "https://a.example.com/1.jpg", deps=deps,
        )
        self.assertEqual(len(downloads), 2)
        self.assertEqual(store.saves, [])

    def test_empty_urls_and_missing_character_are_noops(self):
        store = FakeStore({"xia": _character()})
        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append(url)
            return {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(store, download_image=fake_download)
        images.archive_scene_background("xia", "雨夜街道", "", "", "https://src", deps=deps)
        self.assertEqual(downloads, [])
        self.assertEqual(store.saves, [])

        images.archive_scene_background(
            "ghost", "雨夜街道", "https://a.example.com/1.jpg", "", "https://a.example.com/1.jpg", deps=deps,
        )
        self.assertEqual(downloads, ["https://a.example.com/1.jpg"])
        self.assertEqual(store.saves, [])

    def test_persist_errors_are_swallowed(self):
        store = FakeStore({"xia": _character()})

        def bad_save(char):
            raise RuntimeError("disk full")

        deps = self.deps(
            store,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
            save_character=bad_save,
        )
        images.archive_scene_background(
            "xia", "雨夜街道", "https://a.example.com/1.jpg", "", "https://a.example.com/1.jpg", deps=deps,
        )
        # No exception escaped; the in-memory store was never updated.
        self.assertEqual(store.saves, [])
        self.assertEqual(store.chars["xia"]["backgrounds"], [])


class GenerateSceneBackgroundTests(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.settings = _ready_ai_settings()

    def test_empty_scene_returns_none_without_ai_call(self):
        deps = self.deps(FakeStore(), generate_image=lambda *a, **k: self.fail("generate_image must not be called"))
        self.assertIsNone(images.generate_scene_background(_character(), "", self.settings, deps=deps))

    def test_ai_success_appends_background_and_returns_contract(self):
        store = FakeStore({"xia": _character()})
        lock = RecordingLock()
        calls = []

        def fake_generate(prompt, settings=None, timeout=120):
            calls.append((prompt, settings, timeout))
            return {"path": "assets/backgrounds/ai-1.png", "url": "/assets/backgrounds/ai-1.png"}

        deps = self.deps(store, generate_image=fake_generate, character_lock=lock)
        result = images.generate_scene_background(store.chars["xia"], "雨夜街道", self.settings, deps=deps)

        self.assertEqual(calls, [(
            "日系动画风格场景背景：雨夜街道。画面干净、无人物、无文字、无水印，电影感光影，细节丰富，适合作为角色对话背景。",
            self.settings,
            90,
        )])
        self.assertEqual(set(result), {"scene", "scene_name", "scene_image_url", "scene_source_url", "scene_source_type"})
        self.assertRegex(result["scene"], r"^bg_ai_scene_\d{1,6}$")
        self.assertEqual(result["scene_name"], "雨夜街道")
        self.assertEqual(result["scene_image_url"], "assets/backgrounds/ai-1.png")
        self.assertEqual(result["scene_source_url"], "ai://imagegen")
        self.assertEqual(result["scene_source_type"], "ai_generated")
        self.assertEqual(lock.entered, 1)
        self.assertEqual(lock.exited, 1)
        self.assertEqual(len(store.saves), 1)
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(bg, {
            "id": result["scene"],
            "name": "雨夜街道",
            "image": "assets/backgrounds/ai-1.png",
            "source": "ai://imagegen",
            "source_type": "ai_generated",
            "tags": ["雨夜街道", "AI"],
            "fit": "cover",
            "scale": 100,
            "posX": 50,
            "posY": 50,
            "auto": True,
        })

    def test_existing_background_is_updated_in_place(self):
        store = FakeStore({"xia": _character(backgrounds=[
            {"id": "bg_room", "name": "雨夜街道", "image": "assets/old.png", "source": "old",
             "source_type": "local_image", "tags": ["old"], "fit": "cover", "scale": 90},
        ])})
        deps = self.deps(
            store,
            generate_image=lambda prompt, settings=None, timeout=120: {"path": "assets/backgrounds/ai-new.png", "url": "/x"},
        )
        result = images.generate_scene_background(store.chars["xia"], "雨夜街道", self.settings, deps=deps)

        self.assertEqual(result["scene"], "bg_room")
        self.assertEqual(len(store.chars["xia"]["backgrounds"]), 1)
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(bg["image"], "assets/backgrounds/ai-new.png")
        self.assertEqual(bg["source"], "ai://imagegen")
        self.assertEqual(bg["source_type"], "ai_generated")
        # Tags are derived from the pre-update background, exactly like app.py
        # (including its old source_type "local_image").
        self.assertEqual(bg["tags"], ["old", "雨夜街道", "local_image"])
        self.assertEqual(bg["fit"], "cover")
        self.assertEqual(bg["scale"], 90)
        self.assertEqual(len(store.saves), 1)

    def test_ai_result_without_path_returns_none_before_character_access(self):
        store = FakeStore({"xia": _character()})
        deps = self.deps(
            store,
            generate_image=lambda prompt, settings=None, timeout=120: {"url": "/only-url"},
            load_character=lambda cid: self.fail("load_character must not be called"),
            save_character=lambda char: self.fail("save_character must not be called"),
        )
        self.assertIsNone(images.generate_scene_background(store.chars["xia"], "雨夜街道", self.settings, deps=deps))

    def test_ai_errors_propagate_without_character_writes(self):
        store = FakeStore({"xia": _character()})

        def failing_generate(prompt, settings=None, timeout=120):
            raise RuntimeError("image API down")

        deps = self.deps(store, generate_image=failing_generate)
        with self.assertRaises(RuntimeError) as ctx:
            images.generate_scene_background(store.chars["xia"], "雨夜街道", self.settings, deps=deps)
        self.assertEqual(str(ctx.exception), "image API down")
        self.assertEqual(store.saves, [])

    def test_default_ai_path_uses_http_json_and_save_data_url(self):
        store = FakeStore({"xia": _character()})
        captured = []

        def fake_http(url, payload=None, headers=None, timeout=45):
            captured.append((url, payload, headers, timeout))
            return 200, {"data": [{"b64_json": "QUJD"}]}

        deps = self.deps(store, http_json=fake_http)
        result = images.generate_scene_background(store.chars["xia"], "雨夜街道", self.settings, deps=deps)

        self.assertEqual(result["scene_image_url"], "assets/backgrounds/ai-test.png")
        self.assertEqual(len(captured), 1)
        url, payload, headers, timeout = captured[0]
        self.assertEqual(url, "https://img.example.com/v1/images/generations")
        self.assertEqual(headers, {"Authorization": "Bearer sk-test"})
        self.assertEqual(timeout, 90)
        self.assertEqual(payload["prompt"], "日系动画风格场景背景：雨夜街道。画面干净、无人物、无文字、无水印，电影感光影，细节丰富，适合作为角色对话背景。")
        self.assertEqual(self.saved_data_urls, [("data:image/png;base64,QUJD", "backgrounds", "ai-background")])
        self.assertEqual(store.chars["xia"]["backgrounds"][0]["image"], "assets/backgrounds/ai-test.png")

    def test_falls_back_to_passed_character_when_store_misses(self):
        store = FakeStore()
        char = _character("xia")
        deps = self.deps(
            store,
            generate_image=lambda prompt, settings=None, timeout=120: {"path": "assets/backgrounds/ai-1.png", "url": "/x"},
        )
        result = images.generate_scene_background(char, "雨夜街道", self.settings, deps=deps)
        self.assertEqual(result["scene_name"], "雨夜街道")
        self.assertEqual(len(store.saves), 1)
        self.assertEqual(store.chars["xia"]["backgrounds"][0]["image"], "assets/backgrounds/ai-1.png")


# --- prepare_auto_scene ------------------------------------------------------

class PrepareAutoSceneTests(ServiceTestCase):
    def _search_image(self, **overrides):
        item = {
            "url": "https://cdn.example.com/full-bad.jpg",
            "fallback_url": "https://cdn.example.com/fb.jpg",
            "thumbnail": "https://cdn.example.com/thumb.jpg",
            "title": "雨夜街道 高清 背景",
        }
        item.update(overrides)
        return item

    def test_empty_scene_returns_none(self):
        deps = self.deps(FakeStore(), generate_image=lambda *a, **k: self.fail("must not be called"))
        self.assertIsNone(images.prepare_auto_scene(_character(), "", _ready_ai_settings(), deps=deps))

    def test_existing_exact_background_returns_immediately(self):
        existing = {"id": "bg_existing", "name": "雨夜街道", "tags": ["雨夜街道"]}
        char = _character(backgrounds=[existing])
        store = FakeStore({"xia": char})
        deps = self.deps(
            store,
            generate_image=lambda *a, **k: self.fail("AI must not be called"),
            search_results=lambda *a, **k: self.fail("search must not be called"),
            download_image=lambda *a, **k: self.fail("download must not be called"),
        )
        result = images.prepare_auto_scene(char, "雨夜街道", _ready_ai_settings(), deps=deps)
        self.assertEqual(result, {"scene": "bg_existing", "scene_name": "雨夜街道"})
        self.assertEqual(store.saves, [])
        self.assertEqual(store.loads, [])

    def test_semantic_related_match_is_not_used_by_auto_scene(self):
        # find_related_background("雨夜街道") would match "雨天窗边", but
        # prepare_auto_scene intentionally only accepts exact matches.
        char = _character(backgrounds=[{"id": "rain", "name": "雨天窗边", "tags": ["雨天窗边"]}])
        store = FakeStore({"xia": char})
        deps = self.deps(store)
        self.assertIsNone(images.prepare_auto_scene(char, "雨夜街道", _settings(), deps=deps))
        self.assertEqual(store.saves, [])

    def test_ai_success_returns_generated_scene_and_skips_crawler(self):
        store = FakeStore({"xia": _character()})
        settings = _settings(
            imagegen={"enabled": True, "character_enabled": True, "api_key": "sk-test", "base_url": "https://img.example.com/v1"},
            crawler={"enabled": True, "license_filter": True, "auto_scene": True},
        )
        deps = self.deps(
            store,
            generate_image=lambda prompt, settings=None, timeout=120: {"path": "assets/backgrounds/ai-1.png", "url": "/assets/backgrounds/ai-1.png"},
            search_results=lambda *a, **k: self.fail("search must not be called after AI success"),
            download_image=lambda *a, **k: self.fail("download must not be called after AI success"),
        )
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings, deps=deps)
        self.assertEqual(set(result), {"scene", "scene_name", "scene_image_url", "scene_source_url", "scene_source_type"})
        self.assertRegex(result["scene"], r"^bg_ai_scene_\d{1,6}$")
        self.assertEqual(result["scene_source_type"], "ai_generated")
        self.assertEqual(result["scene_source_url"], "ai://imagegen")
        self.assertNotIn("scene_fallback", result)
        self.assertEqual(store.chars["xia"]["backgrounds"][0]["image"], "assets/backgrounds/ai-1.png")
        self.assertEqual(self.logs, [])

    def test_ai_failure_falls_back_to_search_preview_and_archive(self):
        store = FakeStore({"xia": _character()})
        settings = _settings(
            imagegen={"enabled": True, "character_enabled": True, "api_key": "sk-test", "base_url": "https://img.example.com/v1"},
            crawler={"enabled": True, "license_filter": True, "auto_scene": True},
        )
        image_list = [
            self._search_image(),
            {"url": "https://cdn.example.com/other.jpg", "fallback_url": "https://cdn.example.com/other-fb.jpg",
             "thumbnail": "https://cdn.example.com/other-th.jpg", "title": "城市夜景"},
        ]
        search_calls = []

        def fake_search(query, settings_arg, limit=30, source="all"):
            search_calls.append((query, settings_arg, limit, source))
            return image_list

        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            if url == "https://cdn.example.com/full-bad.jpg":
                raise ValueError("blocked")
            return {"path": "assets/backgrounds/xia-scene-1-abc.jpg", "source_url": url, "content_type": "image/jpeg"}

        def failing_ai(prompt, settings=None, timeout=120):
            raise RuntimeError("boom")

        deps = self.deps(store, generate_image=failing_ai, search_results=fake_search, download_image=fake_download)
        cache = {}
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings, deps=deps, scene_cache=cache)

        self.assertEqual(search_calls, [("雨夜街道 场景 背景", settings, 16, "all")])
        self.assertEqual(downloads, [
            ("https://cdn.example.com/full-bad.jpg", "xia-scene"),
            ("https://cdn.example.com/fb.jpg", "xia-scene"),
        ])
        self.assertRegex(result["scene"], r"^auto_scene_\d+$")
        self.assertEqual(result["scene_name"], "雨夜街道")
        self.assertEqual(result["scene_image_url"], "https://cdn.example.com/thumb.jpg")
        self.assertEqual(result["scene_source_url"], "https://cdn.example.com/full-bad.jpg")
        self.assertEqual(result["scene_source_type"], "crawler_search")
        self.assertEqual(result["scene_fallback"], "search")
        self.assertEqual(self.logs, ["[auto-scene] AI 生图失败，回退联网搜图：boom"])
        self.assertIn("雨夜街道", cache)
        self.assertEqual(cache["雨夜街道"][1], image_list[0])

        # persist_scene_preview saved the remote thumbnail, then the inline
        # archive task replaced it with the downloaded local copy.
        self.assertEqual(len(store.saves), 2)
        bg = store.chars["xia"]["backgrounds"][0]
        self.assertEqual(bg["id"], result["scene"])
        self.assertEqual(bg["image"], "assets/backgrounds/xia-scene-1-abc.jpg")
        self.assertEqual(bg["source"], "https://cdn.example.com/full-bad.jpg")
        self.assertEqual(bg["source_type"], "crawler")
        self.assertEqual(bg["tags"], ["雨夜街道", "crawler"])

    def test_ai_failure_with_crawler_disabled_returns_none(self):
        store = FakeStore({"xia": _character()})
        settings = _ready_ai_settings()
        deps = self.deps(
            store,
            generate_image=lambda prompt, settings=None, timeout=120: (_ for _ in ()).throw(RuntimeError("boom")),
            search_results=lambda *a, **k: self.fail("search must not be called when crawler is disabled"),
            download_image=lambda *a, **k: self.fail("download must not be called when crawler is disabled"),
        )
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings, deps=deps)
        self.assertIsNone(result)
        self.assertEqual(self.logs, ["[auto-scene] AI 生图失败，回退联网搜图：boom"])
        self.assertEqual(store.saves, [])

    def test_disabled_auto_scene_returns_none_without_search(self):
        store = FakeStore({"xia": _character()})
        deps = self.deps(
            store,
            generate_image=lambda *a, **k: self.fail("AI must not be called"),
            search_results=lambda *a, **k: self.fail("search must not be called"),
            download_image=lambda *a, **k: self.fail("download must not be called"),
        )
        result = images.prepare_auto_scene(
            store.chars["xia"], "雨夜街道", _crawler_settings(auto_scene=False), deps=deps,
        )
        self.assertIsNone(result)
        self.assertEqual(store.saves, [])

    def test_search_fallback_without_ai_has_empty_fallback_marker(self):
        store = FakeStore({"xia": _character()})
        settings = _crawler_settings()
        search_calls = []

        def fake_search(query, settings_arg, limit=30, source="all"):
            search_calls.append((query, limit))
            return [self._search_image()]

        downloads = []

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            return {"path": "assets/backgrounds/xia-scene-1-abc.jpg", "source_url": url, "content_type": "image/jpeg"}

        deps = self.deps(
            store,
            generate_image=lambda *a, **k: self.fail("AI must not be called when imagegen is disabled"),
            search_results=fake_search,
            download_image=fake_download,
        )
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings, deps=deps, scene_cache={})

        self.assertEqual(search_calls, [("雨夜街道 场景 背景", 16)])
        self.assertEqual(result["scene_fallback"], "")
        self.assertEqual(result["scene_image_url"], "https://cdn.example.com/thumb.jpg")
        self.assertEqual(result["scene_source_url"], "https://cdn.example.com/full-bad.jpg")
        self.assertEqual(self.logs, [])
        self.assertEqual(downloads, [("https://cdn.example.com/full-bad.jpg", "xia-scene")])
        self.assertEqual(store.chars["xia"]["backgrounds"][0]["image"], "assets/backgrounds/xia-scene-1-abc.jpg")

    def test_character_ai_switch_off_or_none_result_still_falls_back(self):
        def ai_and_crawler_settings(**imagegen):
            settings = _ready_ai_settings(**imagegen)
            settings["crawler"] = {"enabled": True, "license_filter": True, "auto_scene": True}
            return settings

        cases = [
            ("character_ai_off", ai_and_crawler_settings(character_enabled=False),
             lambda prompt, settings=None, timeout=120: self.fail("AI must not be called when character_ai is off")),
            ("ai_returned_none", ai_and_crawler_settings(),
             lambda prompt, settings=None, timeout=120: {"path": ""}),
        ]
        for name, settings, fake_ai in cases:
            with self.subTest(case=name):
                store = FakeStore({"xia": _character()})
                deps = self.deps(
                    store,
                    generate_image=fake_ai,
                    search_results=lambda query, settings, limit=30, source="all": [self._search_image()],
                    download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
                )
                result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings, deps=deps, scene_cache={})
                self.assertEqual(result["scene_fallback"], "")
                self.assertEqual(self.logs, [])

    def test_scene_cache_avoids_second_search_and_respects_ttl(self):
        store = FakeStore({"xia": _character()})
        first = self._search_image()
        cache = {"雨夜街道": (images.time.time(), first)}
        search_calls = []

        def fake_search(query, settings, limit=30, source="all"):
            search_calls.append(query)
            return [{"url": "https://cdn.example.com/new.jpg", "fallback_url": None,
                     "thumbnail": "https://cdn.example.com/new-th.jpg", "title": "新图"}]

        deps = self.deps(
            store,
            search_results=fake_search,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
        )
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", _crawler_settings(), deps=deps, scene_cache=cache)
        self.assertEqual(result["scene_image_url"], first["thumbnail"])
        self.assertEqual(result["scene_source_url"], first["url"])
        self.assertEqual(search_calls, [])

        # Expired cache entry forces a new search and refreshes the cache.
        store2 = FakeStore({"xia2": _character("xia2")})
        cache["雨夜街道"] = (images.time.time() - 1801, first)
        deps2 = self.deps(
            store2,
            search_results=fake_search,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
        )
        result2 = images.prepare_auto_scene(store2.chars["xia2"], "雨夜街道", _crawler_settings(), deps=deps2, scene_cache=cache)
        self.assertEqual(search_calls, ["雨夜街道 场景 背景"])
        self.assertEqual(result2["scene_image_url"], "https://cdn.example.com/new-th.jpg")
        self.assertEqual(cache["雨夜街道"][1]["url"], "https://cdn.example.com/new.jpg")

    def test_empty_or_failing_search_returns_none(self):
        cases = [
            ("empty", lambda query, settings, limit=30, source="all": []),
            ("raises", lambda query, settings, limit=30, source="all": (_ for _ in ()).throw(RuntimeError("search down"))),
        ]
        for name, fake_search in cases:
            with self.subTest(case=name):
                store = FakeStore({"xia": _character()})
                deps = self.deps(
                    store,
                    search_results=fake_search,
                    download_image=lambda *a, **k: self.fail("download must not be called"),
                )
                result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", _crawler_settings(), deps=deps, scene_cache={})
                self.assertIsNone(result)
                self.assertEqual(store.saves, [])

    def test_relevance_prefers_title_matching_scene(self):
        store = FakeStore({"xia": _character()})
        image_list = [
            {"url": "https://cdn.example.com/low.jpg", "fallback_url": None,
             "thumbnail": "https://cdn.example.com/low-th.jpg", "title": "城市夜景"},
            {"url": "https://cdn.example.com/high.jpg", "fallback_url": None,
             "thumbnail": "https://cdn.example.com/high-th.jpg", "title": "雨夜街道 场景 背景"},
        ]
        deps = self.deps(
            store,
            search_results=lambda query, settings, limit=30, source="all": image_list,
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.jpg", "source_url": url, "content_type": "image/jpeg"},
        )
        result = images.prepare_auto_scene(store.chars["xia"], "雨夜街道", _crawler_settings(), deps=deps, scene_cache={})
        self.assertEqual(result["scene_image_url"], "https://cdn.example.com/high-th.jpg")
        self.assertEqual(result["scene_source_url"], "https://cdn.example.com/high.jpg")

    def test_missing_character_id_defaults_to_character(self):
        store = FakeStore({"character": _character("character")})
        char = {"name": "无ID角色", "backgrounds": []}
        deps = self.deps(
            store,
            search_results=lambda query, settings, limit=30, source="all": [self._search_image()],
            download_image=lambda url, prefix="scene": {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"},
        )
        result = images.prepare_auto_scene(char, "雨夜街道", _crawler_settings(), deps=deps, scene_cache={})
        self.assertRegex(result["scene"], r"^auto_scene_\d+$")
        self.assertEqual(store.chars["character"]["backgrounds"][0]["id"], result["scene"])
        self.assertEqual(store.chars["character"]["backgrounds"][0]["image"], "assets/backgrounds/x.png")


# --- ImageService binder / boundary tests ------------------------------------

class ImageServiceTests(ServiceTestCase):
    def test_prepare_auto_scene_uses_service_cache_and_hooks(self):
        store = FakeStore({"xia": _character(), "xia2": _character("xia2")})
        search_calls = []
        downloads = []

        def fake_search(query, settings, limit=30, source="all"):
            search_calls.append((query, limit))
            return [{"url": "https://cdn.example.com/1.jpg", "fallback_url": "https://cdn.example.com/fb.jpg",
                     "thumbnail": "https://cdn.example.com/th.jpg", "title": "雨夜街道"}]

        def fake_download(url, prefix="scene"):
            downloads.append((url, prefix))
            return {"path": "assets/backgrounds/1.png", "source_url": url, "content_type": "image/png"}

        deps = self.deps(store, search_results=fake_search, download_image=fake_download)
        service = images.ImageService(deps)
        self.assertIs(service.deps, deps)

        settings = _crawler_settings()
        result = service.prepare_auto_scene(store.chars["xia"], "雨夜街道", settings)
        self.assertEqual(result["scene_image_url"], "https://cdn.example.com/th.jpg")
        self.assertIn("雨夜街道", service.scene_image_cache)
        self.assertEqual(store.chars["xia"]["backgrounds"][0]["image"], "assets/backgrounds/1.png")

        result2 = service.prepare_auto_scene(store.chars["xia2"], "雨夜街道", settings)
        self.assertEqual(result2["scene_image_url"], "https://cdn.example.com/th.jpg")
        self.assertEqual(len(search_calls), 1)  # second scene served from the service cache
        self.assertEqual(len(downloads), 2)
        self.assertEqual(store.chars["xia2"]["backgrounds"][0]["image"], "assets/backgrounds/1.png")

    def test_provider_and_helper_delegation(self):
        store = FakeStore({"xia": _character(backgrounds=[{"id": "room", "name": "窗边房间", "tags": ["房间"]}])})
        calls = []

        def fake_search(query, settings, limit=30, source="all"):
            calls.append(("search", query, settings, limit, source))
            return [{"url": "https://x.example.com/1.jpg"}]

        def fake_download(url, prefix="scene"):
            calls.append(("download", url, prefix))
            return {"path": "assets/backgrounds/x.png", "source_url": url, "content_type": "image/png"}

        def fake_generate(prompt, settings=None, timeout=120):
            calls.append(("generate", prompt, settings, timeout))
            return {"path": "assets/backgrounds/ai.png", "url": "/assets/backgrounds/ai.png"}

        class FakeCrawler:
            @staticmethod
            def crawl_images(topic, site_type="general", limit=9, asset_dir=None, asset_url_prefix="/assets/assist", license_filter=False):
                calls.append(("assist", topic, site_type, limit, asset_dir, license_filter))
                return {"images": []}

        settings = _crawler_settings()
        deps = self.deps(store, search_results=fake_search, download_image=fake_download,
                         generate_image=fake_generate, crawler=FakeCrawler)
        service = images.ImageService(deps)

        self.assertEqual(service.imagegen_endpoint("https://x/v1"), "https://x/v1/images/generations")
        self.assertEqual(service.scene_english_query("海边"), "anime scenery seaside")
        self.assertEqual(service.parse_bing_image_page("", "q", 3), [])
        self.assertIs(service.find_background(store.chars["xia"], "房间"), store.chars["xia"]["backgrounds"][0])
        self.assertIsNone(service.find_related_background(store.chars["xia"], "雨夜街道"))
        self.assertEqual(service.image_search_results("q", settings, 5), [{"url": "https://x.example.com/1.jpg"}])
        self.assertEqual(service.download_remote_image("https://x.example.com/1.jpg", "p"), {"path": "assets/backgrounds/x.png", "source_url": "https://x.example.com/1.jpg", "content_type": "image/png"})
        self.assertEqual(service.generate_ai_image("prompt", settings, 12), {"path": "assets/backgrounds/ai.png", "url": "/assets/backgrounds/ai.png"})
        self.assertEqual(service.assist_image_search("topic", "anime", 9, settings), {"images": []})

        self.assertEqual(calls, [
            ("search", "q", settings, 5, "all"),
            ("download", "https://x.example.com/1.jpg", "p"),
            ("generate", "prompt", settings, 12),
            ("assist", "topic", "anime", 9, str(self.static_dir / "assets" / "assist"), True),
        ])


class ModuleBoundaryTests(unittest.TestCase):
    def test_module_does_not_import_app_or_api_or_other_services(self):
        source_path = ROOT / "poji" / "services" / "images.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
        self.assertFalse(any(name == "app" or name.startswith("app.") for name in imports), imports)
        self.assertFalse(any(name.startswith("poji.api") for name in imports), imports)
        self.assertFalse(any(name.startswith("poji.services") or name.startswith("services") for name in imports), imports)

    def test_public_api_names_present(self):
        names = [
            "ImagegenConfigError", "imagegen_endpoint", "scene_english_query", "parse_bing_image_page",
            "find_background", "find_related_background", "bing_image_search", "so_image_search",
            "safebooru_image_search", "image_search_results", "assist_image_search", "download_remote_image",
            "persist_scene_preview", "archive_scene_background", "generate_ai_image",
            "search_fallback_background", "generate_scene_background", "prepare_auto_scene",
            "ImageDeps", "ImageService",
        ]
        for name in names:
            self.assertTrue(hasattr(images, name), name)
            self.assertIn(name, images.__all__)


if __name__ == "__main__":
    unittest.main()
