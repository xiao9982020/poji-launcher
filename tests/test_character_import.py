import base64
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app


class CharacterImportTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        self.char_dir = root / "characters"
        self.static_dir = root / "static"
        resources.enter_context(patch.multiple(app, CHAR_DIR=self.char_dir, STATIC_DIR=self.static_dir))
        server = app.PojiHTTPServer(("127.0.0.1", 0), app.Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def import_file(self, payload):
        return self.request("POST", "/api/characters/import", payload, {"Content-Type": "application/json"})

    def test_imports_v1_pack_above_generic_limit_and_keeps_same_named_images(self):
        casual = "assets/characters/old/normal.png"
        formal = "assets/characters/old-formal/normal.png"
        large_image = b"x" * (16 * 1024 * 1024)
        pack = {
            "type": "poji-character",
            "version": 1,
            "character": {
                "id": "old",
                "name": "旧角色",
                "active_outfit": "formal",
                "outfits": [
                    {"id": "casual", "expressions": {"normal": casual}},
                    {"id": "formal", "expressions": {"normal": formal}},
                ],
                "backgrounds": [{"id": "room", "image": casual}],
            },
            "assets": {
                casual: {"data": base64.b64encode(large_image).decode("ascii")},
                formal: {"data": "Zm9ybWFs"},
            },
        }
        status, result = self.import_file(json.dumps(pack).encode())
        self.assertEqual(status, 200, result)
        char = result["character"]
        self.assertNotEqual(char["id"], "old")
        casual_path, formal_path = [outfit["expressions"]["normal"] for outfit in char["outfits"]]
        self.assertEqual(char["expressions"]["normal"], formal_path)
        self.assertEqual(char["backgrounds"][0]["image"], casual_path)
        self.assertEqual((self.static_dir / casual_path).read_bytes(), large_image)
        self.assertEqual((self.static_dir / formal_path).read_bytes(), b"formal")
        status, exported = self.request("GET", f"/api/characters/{char['id']}/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["version"], 1)
        self.assertEqual(set(exported["assets"]), {casual_path, formal_path})

    def test_imports_bom_prefixed_legacy_character_without_overwriting_original(self):
        original = {"id": "old", "name": "旧角色", "expressions": {"normal": "assets/builtin.png"}}
        existing = self.char_dir / "old.json"
        app.write_json(existing, original)
        status, result = self.import_file(json.dumps(original, ensure_ascii=False).encode("utf-8-sig"))
        self.assertEqual(status, 200, result)
        char = result["character"]
        self.assertNotEqual(char["id"], original["id"])
        self.assertEqual(char["outfits"][0]["expressions"], original["expressions"])
        self.assertEqual(app.read_json(existing, {}), original)

    def test_failed_import_leaves_no_partial_character_or_assets(self):
        pack = {
            "type": "poji-character",
            "version": 1,
            "character": {"name": "Invalid package"},
            "assets": {"one.png": {"data": "b2s="}, "two.png": {"data": "bad!"}},
        }
        status, result = self.import_file(json.dumps(pack).encode())
        self.assertEqual(status, 400, result)
        self.assertFalse(list(self.char_dir.glob("*")))
        self.assertFalse(list((self.static_dir / "assets" / "characters").glob("*")))

    def test_rejects_oversize_import_and_invalid_json(self):
        status, result = self.request(
            "POST", "/api/characters/import", headers={"Content-Length": str(app.MAX_CHARACTER_IMPORT_BYTES + 1)}
        )
        self.assertEqual(status, 413, result)
        status, result = self.import_file(b"{")
        self.assertEqual(status, 400, result)


if __name__ == "__main__":
    unittest.main()
