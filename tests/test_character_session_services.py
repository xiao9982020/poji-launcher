"""R02 service tests: CharacterService and SessionService (temp data only)."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from poji.core.storage import LocalStorageProvider
from poji.services.characters import CharacterService
from poji.services.sessions import SessionService


class CharacterServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.char_dir = self.root / "data" / "characters"
        self.session_dir = self.root / "data" / "sessions"
        self.story_dir = self.root / "data" / "stories"
        self.static_dir = self.root / "static"
        for path in (self.char_dir, self.session_dir, self.story_dir, self.static_dir):
            path.mkdir(parents=True)
        self.service = CharacterService(LocalStorageProvider())

    def tearDown(self):
        self.tmp.cleanup()

    def _char(self, **extra):
        char = {
            "id": "test-role", "name": "测试角色", "identity": "测试", "soul": "安静",
            "expressions": {"normal": "assets/characters/test/normal.png"},
            "expression_labels": {"normal": "正常"},
            "backgrounds": [{"id": "room", "name": "窗边房间"}],
            "advanced": {"enabled": True, "variables": {"pw": "ssh 密码 topsecret-123"},
                         "state": {"password": "topsecret-456", "note": "ok"}, "blocks": []},
        }
        char.update(extra)
        return char

    def test_save_load_list_and_legacy_normalization(self):
        saved = self.service.save(self._char(), self.char_dir)
        self.assertEqual(saved["id"], "test-role")
        self.assertIn("created_at", saved)
        self.assertIn("updated_at", saved)
        self.assertEqual(saved["outfits"][0]["id"], "default")
        self.assertEqual(saved["active_outfit"], "default")
        raw = json.loads((self.char_dir / "test-role.json").read_text(encoding="utf-8"))
        # advanced state/variables are redacted on write
        text = json.dumps(raw, ensure_ascii=False)
        self.assertNotIn("topsecret-123", text)
        self.assertNotIn("topsecret-456", text)
        self.assertEqual(raw["advanced"]["state"]["note"], "ok")
        loaded = self.service.load("test-role", self.char_dir)
        self.assertEqual(loaded["name"], "测试角色")
        self.assertIsNone(self.service.load("missing", self.char_dir))
        summaries = self.service.list(self.char_dir)
        self.assertEqual([item["id"] for item in summaries], ["test-role"])
        self.assertEqual(summaries[0]["avatar"], "assets/characters/test/normal.png")

    def test_legacy_character_without_outfits_or_advanced(self):
        legacy = {"id": "legacy", "name": "Legacy", "expressions": {"normal": "n.png"},
                  "expression_labels": {"normal": "正常"}}
        self.service.save(legacy, self.char_dir)
        loaded = self.service.load("legacy", self.char_dir)
        self.assertEqual(loaded["outfits"][0]["id"], "default")
        self.assertFalse(loaded["advanced"]["enabled"])
        self.assertEqual(loaded["advanced"]["blocks"], [])

    def test_export_and_import_pack(self):
        asset = self.static_dir / "assets" / "characters" / "test" / "normal.png"
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b"PNGDATA")
        self.service.save(self._char(), self.char_dir)
        char = self.service.load("test-role", self.char_dir)
        pack = self.service.export_pack(char, self.static_dir)
        self.assertEqual(pack["type"], "poji-character")
        self.assertEqual(pack["version"], 1)
        self.assertIn("assets/characters/test/normal.png", pack["assets"])
        self.assertNotIn("topsecret", json.dumps(pack, ensure_ascii=False))
        # import with an asset -> new id, rewritten path, no overwrite of original
        bundle = {
            "type": "poji-character", "version": 1,
            "character": {"name": "导入角色", "expressions": {"normal": "old.png"},
                          "expression_labels": {"normal": "正常"}},
            "assets": {"old.png": {"mime": "image/png", "data": base64.b64encode(b"NEW").decode()}},
        }
        imported = self.service.import_pack(bundle, self.char_dir, self.static_dir)
        self.assertNotEqual(imported["id"], "test-role")
        self.assertTrue(imported["id"].startswith("导入角色-") or imported["id"].startswith("character-"))
        self.assertTrue(imported["expressions"]["normal"].startswith(f"assets/characters/{imported['id']}/"))
        self.assertTrue((self.static_dir / imported["expressions"]["normal"]).is_file())
        self.assertIsNotNone(self.service.load("test-role", self.char_dir))
        # version 1 pack without assets still imports
        old = {"type": "poji-character", "version": 1, "character": {"name": "Old", "expressions": {"normal": "x.png"}}}
        self.assertIsNotNone(self.service.import_pack(old, self.char_dir, self.static_dir))
        with self.assertRaises(ValueError):
            self.service.import_pack({"type": "wrong", "character": {}}, self.char_dir, self.static_dir)

    def test_delete_guards_and_cleanup(self):
        self.service.save(self._char(), self.char_dir)
        self.service.save(self._char(id="other", name="Other"), self.char_dir)
        (self.session_dir / "s1.json").write_text(json.dumps({"id": "s1", "character_id": "test-role"}), encoding="utf-8")
        (self.story_dir / "test-role.md").write_text("story", encoding="utf-8")
        result = self.service.delete("test-role", self.char_dir, self.session_dir, self.story_dir)
        self.assertEqual(result, {"ok": True, "deleted": "test-role"})
        self.assertFalse((self.session_dir / "s1.json").exists())
        self.assertFalse((self.story_dir / "test-role.md").exists())
        with self.assertRaises(ValueError):
            self.service.delete("other", self.char_dir, self.session_dir, self.story_dir)
        with self.assertRaises(FileNotFoundError):
            self.service.delete("missing", self.char_dir, self.session_dir, self.story_dir)


class SessionServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.session_dir = self.root / "sessions"
        self.story_dir = self.root / "stories"
        self.session_dir.mkdir()
        self.story_dir.mkdir()
        self.service = SessionService(LocalStorageProvider())

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_redacts_title_and_messages(self):
        self.service.save({
            "id": "s1", "character_id": "xia", "title": "ssh 密码 topsecret-123 帮我连",
            "messages": [
                {"role": "user", "content": "ssh 密码 topsecret-123"},
                {"role": "assistant", "content": "好", "password": "topsecret-456"},
            ],
        }, self.session_dir)
        raw = (self.session_dir / "s1.json").read_text(encoding="utf-8")
        self.assertNotIn("topsecret-123", raw)
        self.assertNotIn("topsecret-456", raw)
        self.assertEqual(json.loads(raw)["id"], "s1")
        loaded = self.service.load("s1", self.session_dir)
        self.assertEqual(loaded["character_id"], "xia")
        self.assertEqual(len(loaded["messages"]), 2)
        self.assertIsNone(self.service.load("missing", self.session_dir))

    def test_list_last_and_story(self):
        self.service.save({"id": "s1", "character_id": "xia", "title": "一", "messages": [{"role": "user", "content": "a"}]}, self.session_dir)
        self.service.save({"id": "s2", "character_id": "xia", "title": "二", "messages": []}, self.session_dir)
        items = self.service.list(self.session_dir)
        self.assertEqual({item["id"] for item in items}, {"s1", "s2"})
        self.assertEqual(items[0]["title"], "二")
        self.assertIsNotNone(self.service.last(self.session_dir))
        self.service.append_story({"id": "xia", "name": "小夏"}, "ssh 密码 topsecret-999", "收到", self.story_dir)
        story = (self.story_dir / "xia.md").read_text(encoding="utf-8")
        self.assertNotIn("topsecret-999", story)
        self.assertIn("### ", story)
        self.assertIn("**你**", story)

    def test_clear_history_and_delete(self):
        self.service.save({"id": "s1", "character_id": "xia", "title": "a", "messages": []}, self.session_dir)
        self.service.save({"id": "s2", "character_id": "xia", "title": "b", "messages": []}, self.session_dir)
        self.service.save({"id": "s3", "character_id": "other", "title": "c", "messages": []}, self.session_dir)
        (self.story_dir / "xia.md").write_text("story", encoding="utf-8")
        result = self.service.clear_history({"character_id": "xia", "all": True, "clear_story": True}, self.session_dir, self.story_dir)
        self.assertEqual(result["removed_sessions"], 2)
        self.assertTrue(result["story_cleared"])
        self.assertTrue((self.session_dir / "s3.json").exists())
        self.assertFalse((self.story_dir / "xia.md").exists())
        self.assertTrue(self.service.delete("s3", self.session_dir))
        self.assertFalse((self.session_dir / "s3.json").exists())


if __name__ == "__main__":
    unittest.main()
