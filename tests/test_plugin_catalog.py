import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import app
from poji.core.capabilities import Caller
from poji.core.director_worker import DIRECTOR_CAPABILITY, DIRECTOR_ID
from poji.core.events import EventBus
from poji.core.manifest import load_manifest, ordered_manifests
from poji.core.permissions import PermissionDenied
from poji.core.plugins import PluginUnavailable
from poji.core.runtime import CoreRuntime


OFFICIAL = app.APP_ROOT / "poji" / "official"


class CatalogTests(unittest.TestCase):
    def test_manifest_rejects_wrong_protocol_entrypoint_and_extra_permission(self):
        source = json.loads((OFFICIAL / "director.json").read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "manifest.json"
            for key, value in (("api_version", 2), ("entrypoint", "user_module"), ("permissions", ["files.write"])):
                with self.subTest(key=key):
                    target.write_text(json.dumps({**source, key: value}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_manifest(target, "poji.core.director_worker")

    def test_dependency_order_cycle_missing_and_duplicate_capability(self):
        director = load_manifest(OFFICIAL / "director.json", "poji.core.director_worker")
        todo = load_manifest(OFFICIAL / "task-director.json", "poji.core.plugin_worker")
        dependent = replace(director, dependencies=(todo.id,))
        self.assertEqual(ordered_manifests([dependent, todo]), [todo, dependent])
        with self.assertRaisesRegex(ValueError, "循环"):
            ordered_manifests([dependent, replace(todo, dependencies=(director.id,))])
        with self.assertRaisesRegex(ValueError, "缺失"):
            ordered_manifests([dependent])
        with self.assertRaisesRegex(ValueError, "能力重复"):
            ordered_manifests([todo, replace(director, capabilities=todo.capabilities)])
        with self.assertRaisesRegex(ValueError, "ID 重复"):
            ordered_manifests([director, director])

    def test_uninstall_reinstall_persistence_and_revoked_director_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            core = CoreRuntime(data, app.APP_ROOT, EventBus(), app.load_character)
            core.start()
            try:
                self.assertFalse(core.manager.change(DIRECTOR_ID, "uninstall")["installed"])
                with self.assertRaises(PluginUnavailable):
                    core.manager.submit(DIRECTOR_ID, DIRECTOR_CAPABILITY, {}, "trace", 1)
            finally:
                core.close()
            reopened = CoreRuntime(data, app.APP_ROOT, EventBus(), app.load_character)
            reopened.start()
            try:
                plugin = next(item for item in reopened.plugin_snapshot()["plugins"] if item["id"] == DIRECTOR_ID)
                self.assertFalse(plugin["installed"])
                self.assertFalse(reopened.manager.change(DIRECTOR_ID, "install")["available"])
                self.assertTrue(reopened.manager.change(DIRECTOR_ID, "enable")["available"])
                with self.assertRaises(PermissionDenied):
                    reopened.gateway.invoke(DIRECTOR_CAPABILITY, {}, Caller("untrusted", frozenset()))
            finally:
                reopened.close()

    def test_image_fallback_requires_explicit_search_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            core = CoreRuntime(
                Path(tmp), app.APP_ROOT, EventBus(), app.load_character,
                image_fallback=lambda prompt: calls.append(prompt) or {"path": "test.png"},
            )
            try:
                self.assertIsNone(core.fallback_image("sample", authorized=False))
                self.assertEqual(calls, [])
                self.assertEqual(core.fallback_image("sample", authorized=True), {"path": "test.png"})
                self.assertEqual(calls, ["sample"])
            finally:
                core.close()
