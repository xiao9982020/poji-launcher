"""R02 API request-handler tests with fake dependencies (no HTTP/app import)."""
from __future__ import annotations

import unittest

from poji.api.routes import ApiDependencies, ApiRoutes


def _deps(**overrides):
    state = {
        "settings": {"behavior": {"resume_last": True}, "models": {"chat": {"model": "m", "api_key": "secret"}, "vision": {"model": "v"}}},
        "characters": [{"id": "xia", "name": "小夏"}],
        "sessions": [{"id": "s1"}],
        "story": "story text",
        "last": {"id": "s1"},
    }
    base = dict(
        load_settings=lambda: state["settings"],
        public_settings=lambda s: {**s, "models": {"chat": {"model": "m", "api_key": ""}, "vision": {"model": "v"}}},
        save_settings_from_client=lambda body: {**state["settings"], **body, "saved": True},
        reset_settings=lambda: {"reset": True, "behavior": {"resume_last": True}, "models": {}},
        list_characters=lambda: state["characters"],
        load_character=lambda cid: {"id": cid, "name": "角色"} if cid != "missing" else None,
        save_character=lambda char: {**char, "updated_at": "now"},
        delete_character=lambda cid: {"ok": True, "deleted": cid},
        initialize_backgrounds=lambda cid: {"id": cid, "backgrounds": []} if cid != "missing" else None,
        list_sessions=lambda: state["sessions"],
        last_session=lambda: state["last"],
        load_session=lambda sid: {"id": sid} if sid == "s1" else None,
        read_story=lambda cid: state["story"],
        clear_history=lambda body: {"ok": True, "removed_sessions": 2, "story_cleared": True},
        export_character=lambda cid: {"type": "poji-character", "version": 1, "character": {"id": cid}, "assets": {}},
        import_character=lambda bundle: {"id": "new-123", "name": "导入"},
        desktop_input_available=lambda: True,
        portable_runtime=False,
        ocr_ready=lambda: False,
    )
    base.update(overrides)
    return base


class ApiRoutesTests(unittest.TestCase):
    def setUp(self):
        self.api = ApiRoutes(ApiDependencies(**_deps()))

    def test_health_and_state(self):
        status, body = self.api.health()
        self.assertEqual(status, 200)
        self.assertTrue(body["desktop_input"])
        self.assertFalse(body["ocr"])
        status, body = self.api.state()
        self.assertEqual(status, 200)
        self.assertEqual(body["characters"], [{"id": "xia", "name": "小夏"}])
        self.assertNotIn("secret", str(body["settings"]["models"]["chat"].get("api_key", "")))
        self.assertEqual(body["last_session"], {"id": "s1"})

    def test_settings_status_and_resume_last(self):
        self.assertEqual(self.api.status()[1]["mode"], "real")
        self.assertEqual(self.api.settings_get()[1]["ok"], True)
        status, body = self.api.settings_save({"behavior": {"max_history": 5}})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["saved"], True)
        status, body = self.api.settings_reset()
        self.assertEqual(status, 200)
        self.assertTrue(body["settings"]["reset"])
        # resume_last=False -> no last session in state
        api = ApiRoutes(ApiDependencies(**_deps(load_settings=lambda: {"behavior": {"resume_last": False}, "models": {}})))
        self.assertIsNone(api.state()[1]["last_session"])

    def test_character_routes(self):
        self.assertEqual(self.api.characters_list()[1]["characters"][0]["id"], "xia")
        self.assertEqual(self.api.character_get("xia")[1]["character"]["id"], "xia")
        self.assertEqual(self.api.character_get("missing")[0], 404)
        export_status, export = self.api.character_export("xia")
        self.assertEqual(export_status, 200)
        self.assertEqual(export["bundle"]["type"], "poji-character")
        self.assertEqual(self.api.character_export("missing")[0], 404)
        saved = self.api.character_save("xia", {"name": "新名字"})
        self.assertEqual(saved[1]["character"]["id"], "xia")
        self.assertEqual(saved[1]["character"]["updated_at"], "now")
        initialized = self.api.backgrounds_init("xia")
        self.assertEqual(initialized[1]["character"]["id"], "xia")
        self.assertEqual(self.api.backgrounds_init("missing")[0], 404)
        imported = self.api.character_import({"type": "poji-character", "character": {}})
        self.assertEqual(imported[1]["character"]["id"], "new-123")

    def test_import_and_delete_errors(self):
        def bad_import(bundle):
            raise ValueError("不是有效的角色包")
        api = ApiRoutes(ApiDependencies(**_deps(import_character=bad_import)))
        status, body = api.character_import({})
        self.assertEqual(status, 400)
        self.assertIn("角色包", body["error"])
        self.assertEqual(self.api.character_delete("bad/id")[0], 400)
        self.assertEqual(self.api.character_delete("xia")[1]["deleted"], "xia")

    def test_sessions_story_history(self):
        self.assertEqual(self.api.sessions_list()[1]["sessions"], [{"id": "s1"}])
        self.assertEqual(self.api.session_last()[1]["session"], {"id": "s1"})
        self.assertEqual(self.api.session_get("s1")[1]["ok"], True)
        self.assertEqual(self.api.session_get("missing")[0], 404)
        self.assertEqual(self.api.story_get("xia")[1]["story"], "story text")
        status, body = self.api.history_clear({"all": True, "character_id": "xia"})
        self.assertEqual((status, body["removed_sessions"]), (200, 2))


if __name__ == "__main__":
    unittest.main()
