"""Architecture baseline / characterization tests for the Poji Core refactor.

These tests intentionally lock public contracts (routes, settings, character
shape, prompt order, catalogs, widget actions and credential redaction) that
must not change while the monolith is split into core + plugins. They do not
write to the user's data directory.
"""
from __future__ import annotations

import ast
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app  # noqa: E402


def _handler_paths(method: str) -> set[str]:
    """Collect literal API paths handled by a Handler.do_* method."""
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    handler = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "Handler")
    fn = next(m for m in handler.body if isinstance(m, ast.FunctionDef) and m.name == method)
    segment = "\n".join(source.splitlines()[fn.lineno - 1:fn.end_lineno])
    paths: set[str] = set()
    for pattern in (r'path\s*==\s*"([^"]+)"', r'path\.startswith\("([^"]+)"\)'):
        paths.update(re.findall(pattern, segment))
    return {p for p in paths if p.startswith("/api") or p == "/"}


class RouteInventoryTests(unittest.TestCase):
    def test_get_routes_are_frozen(self):
        expected = {
            "/", "/api/browser-fetch", "/api/characters", "/api/characters/", "/api/core/tasks", "/api/core/plugins",
            "/api/genesis/", "/api/health", "/api/image-proxy", "/api/location", "/api/location-search",
            "/api/map-image", "/api/places", "/api/radio/search", "/api/radio/stream",
            "/api/session/", "/api/session/last", "/api/sessions", "/api/settings",
            "/api/state", "/api/status", "/api/story", "/api/tv/proxy", "/api/weather",
        }
        self.assertEqual(_handler_paths("do_GET"), expected)

    def test_post_routes_are_frozen(self):
        expected = {
            "/api/advanced/run", "/api/assist-download", "/api/assist-search",
            "/api/background-url", "/api/browser-search", "/api/characters/",
            "/api/characters/import", "/api/chat", "/api/chat-todo/connect", "/api/core/tasks", "/api/core/plugins", "/api/history/clear",
            "/api/genesis/", "/api/image-search", "/api/imagegen", "/api/map-location", "/api/proactive",
            "/api/reset-settings", "/api/scene-image", "/api/session/delete",
            "/api/session/save", "/api/settings", "/api/ssh/connect",
            "/api/ssh/disconnect", "/api/ssh/run", "/api/test-model", "/api/tictactoe",
            "/api/touch", "/api/upload", "/api/upload-media", "/api/vision",
        }
        self.assertEqual(_handler_paths("do_POST"), expected)

    def test_delete_routes_are_frozen(self):
        self.assertEqual(_handler_paths("do_DELETE"), {"/api/characters/"})


class FrontendContractTests(unittest.TestCase):
    def test_script_order_and_widget_hooks(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        order = ["app.js", "advanced.js", "filters.js", "hls.min.js", "midi.js", "tv.js", "radio.js", "ssh.js"]
        positions = [html.index(name) for name in order]
        self.assertEqual(positions, sorted(positions))
        for element_id in ("widgetMidi", "widgetTv", "widgetRadio", "widgetSsh", "widgetLauncherButton", "stage"):
            self.assertIn(f'id="{element_id}"', html)
        for hook in ("window.PojiAdvanced", "window.PojiFilters", "window.PojiMidi", "window.PojiTv", "window.PojiRadio", "window.PojiSsh"):
            self.assertIn(hook, html + (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8") + "".join(
                (ROOT / "static" / "js" / name).read_text(encoding="utf-8") for name in ("advanced.js", "filters.js", "midi.js", "tv.js", "radio.js", "ssh.js")
            ))

    def test_local_storage_keys_are_stable(self):
        scripts = "".join(
            (ROOT / "static" / "js" / name).read_text(encoding="utf-8")
            for name in ("app.js", "advanced.js", "filters.js", "midi.js", "ssh.js")
        )
        for key in (
            "poji.filter", "poji.filter.custom", "poji.widgetGeometry", "poji.character",
            "poji.dual", "poji.midi.song.v1", "poji.midi.prefs.v1", "poji.ssh.form",
        ):
            self.assertIn(key, scripts)


class SettingsContractTests(unittest.TestCase):
    def test_default_sections_and_secret_paths(self):
        self.assertEqual(
            set(app.DEFAULT_SETTINGS),
            {"models", "search", "imagegen", "crawler", "map", "behavior", "time", "user", "ui", "local_tools"},
        )
        self.assertEqual(app.SECRET_PATHS, (
            ("models", "chat", "api_key"), ("models", "vision", "api_key"),
            ("search", "api_key"), ("imagegen", "api_key"),
            ("map", "tencent_key"), ("map", "weather_key"),
        ))
        example = json.loads((ROOT / "data" / "settings.example.json").read_text(encoding="utf-8"))
        self.assertEqual(set(example), set(app.DEFAULT_SETTINGS))
        for section in ("models", "search", "imagegen", "map", "behavior", "local_tools"):
            self.assertIsInstance(example.get(section), dict)
        for path in app.SECRET_PATHS:
            value = example
            for key in path:
                self.assertIn(key, value)
                value = value[key]
            self.assertEqual(str(value), "")

    def test_public_settings_masks_keys_and_preserves_existing(self):
        settings = copy.deepcopy(app.DEFAULT_SETTINGS)
        settings["models"]["chat"]["api_key"] = "test-secret-chat"
        settings["map"]["weather_key"] = "test-secret-weather"
        public = app.public_settings(settings)
        self.assertEqual(public["models"]["chat"]["api_key"], "")
        self.assertEqual(public["map"]["weather_key"], "")
        self.assertTrue(public["_keys_set"]["models.chat.api_key"])
        self.assertTrue(public["_keys_set"]["map.weather_key"])
        self.assertIn("armor_core_default", public)
        with tempfile.TemporaryDirectory() as tmp:
            old = app.SETTINGS_FILE
            app.SETTINGS_FILE = Path(tmp) / "settings.json"
            try:
                app.save_settings(settings)
                updated = {"models": {"chat": {"api_key": ""}}, "behavior": {"max_history": 12}}
                merged = app.save_settings_from_client(updated)
                self.assertEqual(merged["models"]["chat"]["api_key"], "test-secret-chat")
                self.assertEqual(app.load_settings()["models"]["chat"]["api_key"], "test-secret-chat")
                self.assertEqual(merged["behavior"]["max_history"], 12)
            finally:
                app.SETTINGS_FILE = old


class CharacterAndPromptContractTests(unittest.TestCase):
    def test_demo_characters_keep_required_shape(self):
        for cid in ("xia", "xiaoyi", "xiaomajiang"):
            char = app.load_character(cid)
            self.assertIsNotNone(char, cid)
            self.assertEqual(char["id"], cid)
            for key in ("name", "identity", "soul", "expression_labels", "expressions", "outfits", "backgrounds", "touch", "layout", "advanced"):
                self.assertIn(key, char, f"{cid}:{key}")
            self.assertIsInstance(char["outfits"], list)
            self.assertTrue(char["outfits"])
            self.assertIsInstance(char["backgrounds"], list)
            for key in ("enabled", "edit_mode", "variables", "state", "blocks"):
                self.assertIn(key, char["advanced"], f"{cid}:advanced.{key}")
            for outfit in char["outfits"]:
                for value in (outfit.get("expressions") or {}).values():
                    if isinstance(value, str) and value.startswith("assets/"):
                        self.assertTrue((ROOT / "static" / value).is_file(), f"missing asset {value}")

    def test_legacy_character_normalization(self):
        legacy = {
            "id": "legacy",
            "name": "Legacy",
            "expressions": {"normal": "assets/characters/xia/normal.png"},
            "expression_labels": {"normal": "正常"},
            "backgrounds": [{"id": "room", "name": "房间"}],
        }
        app.normalize_outfits(legacy)
        app.normalize_backgrounds(legacy)
        app.normalize_advanced(legacy)
        self.assertEqual(legacy["outfits"][0]["id"], "default")
        self.assertEqual(legacy["active_outfit"], "default")
        for key in ("enabled", "edit_mode", "variables", "state", "blocks"):
            self.assertIn(key, legacy["advanced"])
        self.assertEqual(legacy["advanced"]["enabled"], False)
        self.assertIsInstance(legacy["advanced"]["blocks"], list)
        self.assertTrue(legacy["backgrounds"][0].get("id"))

    def test_prompt_order_and_armor_last(self):
        char = app.load_character("xia")
        settings = copy.deepcopy(app.DEFAULT_SETTINGS)
        settings["behavior"]["custom_rules"] = "CUSTOM-RULE-MARKER"
        settings["behavior"]["armor_break_enabled"] = True
        prompt = app.build_system_prompt(
            char, settings, environment_context="ENV-MARKER",
            extra_context="【小组件控制】\nWIDGET-MARKER\n\n【行为理解】\nBEHAVIOR-MARKER",
        )
        indices = [prompt.index(marker) for marker in (
            "必须遵守", "联网检索范围", "ENV-MARKER", "CUSTOM-RULE-MARKER", "WIDGET-MARKER", "BEHAVIOR-MARKER",
        )]
        self.assertEqual(indices, sorted(indices))
        armor = app.armor_core_prompt(settings, char)
        self.assertTrue(prompt.rstrip().endswith(armor.rstrip()))
        self.assertGreater(prompt.index(armor[:40]), prompt.index("BEHAVIOR-MARKER"))
        settings["behavior"]["armor_break_enabled"] = False
        no_armor = app.build_system_prompt(char, settings, extra_context="EXTRA")
        self.assertFalse(no_armor.rstrip().endswith(armor.rstrip()))


class CatalogAndWidgetContractTests(unittest.TestCase):
    def test_widget_actions_and_catalog_counts(self):
        self.assertEqual(
            set(app.WIDGET_ACTIONS),
            {"clock", "audio", "video", "browser", "tictactoe", "assist", "midi", "tv", "radio", "ssh"},
        )
        self.assertEqual(len(app.MIDI_STYLES), 13)
        self.assertEqual(len(app.MIDI_PRESETS), 27)
        tv = app.tv_catalog()
        radio = app.radio_catalog()
        self.assertEqual(len(tv), 30)
        self.assertEqual(len({c["country"] for c in tv}), 24)
        self.assertEqual(len(radio["stations"]), 18)
        self.assertEqual(len(radio["countries"]), 60)
        self.assertEqual(len(radio["tags"]), 27)
        self.assertIn("postpunk", app.MIDI_STYLES)
        self.assertIn("ssh", app.WIDGET_ACTIONS)
        self.assertIn("search", app.WIDGET_ACTIONS["radio"])

    def test_advanced_block_catalog(self):
        self.assertEqual(len(app.ADVANCED_BLOCK_TYPES), 19)
        self.assertIn("action_task_ready_count", app.ADVANCED_BLOCK_TYPES)
        self.assertEqual(set(app.ADVANCED_EVENTS), {"event_chat", "event_load", "event_manual"})
        self.assertEqual(len(app.ADVANCED_CONDITION_TYPES), 8)
        self.assertEqual(app.ADVANCED_MAX_STEPS, 160)


class StorageAndToolSecurityContractTests(unittest.TestCase):
    def test_session_and_story_redact_ssh_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_session, old_story = app.SESSION_DIR, app.STORY_DIR
            app.SESSION_DIR = Path(tmp) / "sessions"
            app.STORY_DIR = Path(tmp) / "stories"
            app.SESSION_DIR.mkdir()
            app.STORY_DIR.mkdir()
            try:
                app.save_session({
                    "id": "s_baseline",
                    "character_id": "xia",
                    "title": "普通标题",
                    "messages": [{"role": "user", "content": "ssh 密码 topsecret-123"}],
                })
                raw_session = (app.SESSION_DIR / "s_baseline.json").read_text(encoding="utf-8")
                self.assertNotIn("topsecret-123", raw_session)
                app.append_story({"id": "xia", "name": "小夏"}, "ssh 密码 topsecret-123", "收到")
                story = (app.STORY_DIR / "xia.md").read_text(encoding="utf-8")
                self.assertNotIn("topsecret-123", story)
                self.assertIn("***", story)
            finally:
                app.SESSION_DIR, app.STORY_DIR = old_session, old_story

    def test_local_tool_path_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            settings = copy.deepcopy(app.DEFAULT_SETTINGS)
            settings["local_tools"]["root"] = str(root)
            settings["local_tools"]["allow_any_path"] = False
            inside = app.local_tool_path("sub/file.txt", settings)
            self.assertEqual(inside, (root / "sub" / "file.txt").resolve())
            with self.assertRaises(ValueError):
                app.local_tool_path(str(Path(tmp) / "outside.txt"), settings)
            settings["local_tools"]["allow_any_path"] = True
            self.assertEqual(app.local_tool_path(str(Path(tmp) / "outside.txt"), settings), (Path(tmp) / "outside.txt").resolve())

    def test_gitignore_guards_private_runtime_data(self):
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pattern in ("runtime/", "data/settings.json", "data/sessions/*.json", "data/ssh_known_hosts.json", "data/*.log"):
            self.assertIn(pattern, ignore)


if __name__ == "__main__":
    unittest.main()
