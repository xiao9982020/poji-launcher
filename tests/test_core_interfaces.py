"""R02 core interface tests: EventBus, StorageProvider, ModelGateway,
PermissionManager, ToolRegistry, AuditLog, SettingsService, bind policy.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from poji.core.audit import AuditLog
from poji.core.config import DEFAULT_SETTINGS, SECRET_PATHS, resolve_bind_host
from poji.core.events import EventBus
from poji.core.model_gateway import ModelGateway, ModelRequest, ModelResponse
from poji.core.permissions import PermissionDenied, PermissionManager
from poji.core.settings import SettingsService
from poji.core.storage import LocalStorageProvider, MemoryStorageProvider, StorageProvider
from poji.core.tools import ToolRegistry, ToolSpec


def _settings(**kwargs) -> dict:
    settings = json.loads(json.dumps(DEFAULT_SETTINGS))
    for section, values in kwargs.items():
        settings.setdefault(section, {}).update(values)
    return settings


class EventBusTests(unittest.TestCase):
    def test_publish_subscribe_unsubscribe_order_and_wildcard(self):
        bus = EventBus()
        seen = []
        first = lambda event, **kw: seen.append(("first", event, kw))
        second = lambda event, **kw: seen.append(("second", event, kw))
        bus.subscribe("tool.executed", first)
        bus.subscribe("tool.executed", second)
        bus.subscribe("*", lambda event, **kw: seen.append(("wild", event)))
        self.assertEqual(bus.publish("tool.executed", tool="file", ok=True), 3)
        self.assertEqual([item[0] for item in seen], ["first", "second", "wild"])
        seen.clear()
        unsub = bus.subscribe("x", second)
        unsub()
        bus.publish("x")
        self.assertEqual(seen, [("wild", "x")])

    def test_handler_failure_is_isolated(self):
        bus = EventBus()
        calls = []
        bus.subscribe("x", lambda event, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.subscribe("x", lambda event, **kw: calls.append("ok"))
        self.assertEqual(bus.publish("x"), 2)
        self.assertEqual(calls, ["ok"])
        self.assertEqual(bus.errors, 1)

    def test_invalid_event(self):
        with self.assertRaises(ValueError):
            EventBus().publish("")


class StorageProviderTests(unittest.TestCase):
    def _roundtrip(self, provider):
        self.assertIsInstance(provider, StorageProvider)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "nested" / "data.json"
            provider.write_json(target, {"a": [1, 2], "中文": "值"})
            self.assertEqual(provider.read_json(target, {}), {"a": [1, 2], "中文": "值"})
            self.assertFalse((target.parent / "data.json.tmp").exists())
            provider.write_text(root / "note.md", "hello")
            provider.append_text(root / "note.md", "\nworld")
            self.assertEqual(provider.read_text(root / "note.md"), "hello\nworld")
            self.assertTrue(provider.exists(target))
            self.assertEqual(provider.list_files(root / "nested", "*.json"), [target])
            self.assertGreater(provider.mtime(target), 0)
            self.assertTrue(provider.delete(target))
            self.assertFalse(provider.exists(target))
            self.assertEqual(provider.read_json(target, {"fallback": True}), {"fallback": True})

    def test_local_storage_provider(self):
        self._roundtrip(LocalStorageProvider())

    def test_memory_storage_provider(self):
        provider = MemoryStorageProvider()
        self.assertIsInstance(provider, StorageProvider)
        provider.write_json(Path("x/y.json"), {"a": 1})
        self.assertEqual(provider.read_json(Path("x/y.json")), {"a": 1})
        provider.write_text(Path("x/n.md"), "hi")
        provider.append_text(Path("x/n.md"), "!")
        self.assertEqual(provider.read_text(Path("x/n.md")), "hi!")
        self.assertTrue(provider.delete(Path("x/y.json")))
        self.assertFalse(provider.delete(Path("x/y.json")))


class SettingsServiceTests(unittest.TestCase):
    def test_load_merge_mask_preserve_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            service = SettingsService(LocalStorageProvider())
            loaded = service.load(path)
            self.assertEqual(set(loaded), set(DEFAULT_SETTINGS))
            self.assertEqual(loaded["local_tools"]["allow_any_path"], False)
            # merge + unknown key retention + secret masking
            service.save(path, {
                "models": {"chat": {"api_key": "sk-test-chat", "model": "m1"}},
                "search": {"api_key": "sk-test-search"},
                "custom_future": {"keep": 1},
            })
            loaded = service.load(path)
            self.assertEqual(loaded["models"]["chat"]["model"], "m1")
            self.assertEqual(loaded["custom_future"], {"keep": 1})
            public = service.public_view(loaded, "ARMOR")
            self.assertEqual(public["models"]["chat"]["api_key"], "")
            self.assertEqual(public["armor_core_default"], "ARMOR")
            self.assertTrue(public["_keys_set"]["models.chat.api_key"])
            self.assertNotIn("sk-test-chat", json.dumps(public, ensure_ascii=False))
            # empty/__KEEP__ preserves secrets; deep merge keeps others
            merged = service.save_from_client(path, {
                "models": {"chat": {"api_key": "", "temperature": 0.5}},
                "search": {"api_key": "__KEEP__"},
                "behavior": {"max_history": 8},
            })
            self.assertEqual(merged["models"]["chat"]["api_key"], "sk-test-chat")
            self.assertEqual(merged["search"]["api_key"], "sk-test-search")
            self.assertEqual(merged["models"]["chat"]["temperature"], 0.5)
            self.assertEqual(merged["behavior"]["max_history"], 8)
            self.assertEqual(merged["custom_future"], {"keep": 1})
            # reset preserves secrets but restores defaults
            fresh = service.reset(path)
            self.assertEqual(fresh["models"]["chat"]["api_key"], "sk-test-chat")
            self.assertEqual(fresh["search"]["api_key"], "sk-test-search")
            self.assertEqual(fresh["behavior"]["max_history"], 24)
            self.assertNotIn("custom_future", fresh)  # reset restores the default schema
            self.assertEqual(len(SECRET_PATHS), 6)


class ModelGatewayTests(unittest.TestCase):
    def test_request_response_and_metadata(self):
        bus = EventBus()
        events = []
        bus.subscribe("*", lambda event, **kw: events.append((event, kw)))
        captured = {}

        def transport(config, messages, max_tokens, temperature):
            captured.update(config=config, messages=messages, max_tokens=max_tokens, temperature=temperature)
            return "hello"

        gateway = ModelGateway(transport=transport, event_bus=bus)
        response = gateway.chat(
            {"api_key": "secret", "model": "m", "provider": "test"},
            [{"role": "user", "content": "hi"}], max_tokens=12, temperature=0.1,
        )
        self.assertIsInstance(response, ModelResponse)
        self.assertEqual(response.text, "hello")
        self.assertEqual(response.model, "m")
        self.assertEqual(captured["max_tokens"], 12)
        self.assertEqual(captured["temperature"], 0.1)
        self.assertEqual(events[0][0], "model.completed")
        self.assertEqual(events[0][1]["kind"], "chat")
        self.assertNotIn("secret", json.dumps(events, ensure_ascii=False))

    def test_default_transport_requires_key_and_validation(self):
        gateway = ModelGateway()
        with self.assertRaises(RuntimeError) as ctx:
            gateway.chat({"api_key": ""}, [{"role": "user", "content": "hi"}])
        self.assertIn("API Key", str(ctx.exception))
        with self.assertRaises(ValueError):
            gateway.chat({"api_key": "x"}, [])

    def test_complete_and_error_event(self):
        bus = EventBus()
        events = []
        bus.subscribe("*", lambda event, **kw: events.append(event))
        gateway = ModelGateway(transport=lambda *a: (_ for _ in ()).throw(RuntimeError("bad")), event_bus=bus)
        req = ModelRequest(config={"api_key": "k"}, messages=[{"role": "user", "content": "x"}], kind="director")
        with self.assertRaises(RuntimeError):
            gateway.complete(req)
        self.assertIn("model.failed", events)
        vision_gateway = ModelGateway(transport=lambda *a: "seen")
        self.assertEqual(
            vision_gateway.chat({"api_key": "k"}, [{"role": "user", "content": "x"}], kind="vision").kind,
            "vision",
        )


class PermissionManagerTests(unittest.TestCase):
    def setUp(self):
        self.manager = PermissionManager()

    def test_default_allow_any_path_is_false_and_root_guard(self):
        settings = _settings()
        self.assertFalse(settings["local_tools"]["allow_any_path"])
        root = Path(settings["local_tools"]["root"]).resolve()
        inside = self.manager.resolve_path("notes/a.txt", settings)
        self.assertEqual(inside, root / "notes" / "a.txt")
        with self.assertRaises(PermissionDenied):
            self.manager.resolve_path(str(Path(tempfile.gettempdir()) / "outside.txt"), settings)

    def test_explicit_any_path_and_delete_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            settings = _settings(local_tools={"root": str(root), "allow_any_path": True})
            outside = Path(tmp) / "outside.txt"
            self.assertEqual(self.manager.resolve_path(str(outside), settings), outside.resolve())
            with self.assertRaises(PermissionDenied):
                self.manager.resolve_path(str(root), settings, for_delete=True)
            with self.assertRaises(PermissionDenied):
                self.manager.resolve_path(str(Path(root.anchor)), settings, for_delete=True)
            self.assertEqual(self.manager.resolve_path("sub/file", _settings(local_tools={"root": str(root), "allow_any_path": False})), (root / "sub" / "file").resolve())

    def test_tool_gates(self):
        settings = _settings()
        self.manager.check_tool("file", "read", settings)
        self.manager.check_tool("map", "nearby", settings)
        self.manager.check_tool("assist", "image_search", settings)
        off = _settings(local_tools={"enabled": False})
        with self.assertRaises(PermissionDenied):
            self.manager.check_tool("file", "read", off)
        with self.assertRaises(PermissionDenied):
            self.manager.check_tool("desktop", "click", off)
        system_off = _settings(behavior={"system_control_enabled": False})
        with self.assertRaises(PermissionDenied):
            self.manager.check_tool("desktop", "click", system_off)
        self.assertFalse(self.manager.system_control_enabled(system_off))
        desktop_off = _settings(local_tools={"desktop": False})
        with self.assertRaises(PermissionDenied):
            self.manager.check_tool("desktop", "click", desktop_off)
        self.assertFalse(self.manager.widget_control_enabled(_settings(behavior={"character_widget_control": False})))

    def test_bind_host_loopback_only(self):
        for host in ("127.0.0.1", "localhost", "::1", "", None):
            self.assertIn(resolve_bind_host(host), ("127.0.0.1", "localhost", "::1"))
        for host in ("0.0.0.0", "192.168.1.2", "example.com"):
            with self.assertRaises(ValueError):
                resolve_bind_host(host)


class ToolRegistryTests(unittest.TestCase):
    def setUp(self):
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe("*", lambda event, **kw: self.events.append((event, kw)))
        self.manager = PermissionManager()
        self.registry = ToolRegistry(permissions=self.manager, event_bus=self.bus)
        self.settings = _settings(local_tools={"root": tempfile.gettempdir(), "allow_any_path": False})

        def normalize(item, settings, ctx):
            if item.get("tool") != "demo" or item.get("action") not in {"read", "write"}:
                return None
            return {"tool": "demo", "action": item["action"], "value": str(item.get("value") or "")[:20]}

        def execute(action, settings, ctx):
            if action["action"] == "write" and action["value"] == "fail":
                raise RuntimeError("exec failed")
            return {"ok": True, "echo": action["value"]}

        self.registry.register(ToolSpec("demo", frozenset({"read", "write"}), normalize, execute, risk="write"))

        def deny(action, settings):
            raise PermissionDenied("blocked by test policy")

        self.registry.register(ToolSpec("forbidden", frozenset({"go"}), lambda i, s, c: {"tool": "forbidden", "action": "go"}, lambda a, s, c: {"ok": True}, authorize=deny))

    def test_register_and_normalize(self):
        self.assertEqual(self.registry.names(), ["demo", "forbidden"])
        with self.assertRaises(ValueError):
            self.registry.register(ToolSpec("demo", frozenset({"read"}), lambda i, s, c: None, lambda a, s, c: {}))
        clean = self.registry.normalize_actions([
            {"tool": "demo", "action": "read", "value": "x" * 50},
            {"tool": "demo", "action": "nope"},
            {"tool": "unknown"},
            "bad",
        ], self.settings)
        self.assertEqual(clean, [{"tool": "demo", "action": "read", "value": "x" * 20}])
        self.assertEqual(len(self.registry.normalize_actions([{"tool": "demo", "action": "read"}] * 10, self.settings)), 5)

    def test_invoke_success_and_events(self):
        result = self.registry.invoke({"tool": "demo", "action": "read", "value": "ok"}, self.settings)
        self.assertEqual(result, {"ok": True, "echo": "ok"})
        self.assertTrue(any(event == "tool.executed" and payload["tool"] == "demo" for event, payload in self.events))

    def test_invoke_permission_denied_and_errors(self):
        with self.assertRaises(PermissionDenied):
            self.registry.invoke({"tool": "forbidden", "action": "go"}, self.settings)
        self.assertTrue(any(event == "permission.denied" for event, _ in self.events))
        with self.assertRaises(ValueError):
            self.registry.invoke({"tool": "demo", "action": "nope"}, self.settings)
        with self.assertRaises(RuntimeError):
            self.registry.invoke({"tool": "demo", "action": "write", "value": "fail"}, self.settings)
        self.assertTrue(any(event == "tool.executed" and payload.get("ok") is False for event, payload in self.events))

    def test_execute_actions_captures_errors(self):
        results = self.registry.execute_actions([
            {"tool": "demo", "action": "read", "value": "ok"},
            {"tool": "forbidden", "action": "go"},
        ], self.settings)
        self.assertEqual(results[0]["ok"], True)
        self.assertEqual(results[1]["ok"], False)


class AuditLogTests(unittest.TestCase):
    def test_redacts_and_records_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus()
            audit = AuditLog(Path(tmp) / "audit.log", bus)
            try:
                bus.publish("tool.executed", tool="file", action="write", ok=True,
                            result={"content": "ssh 密码 topsecret-123", "api_key": "sk-hidden"})
                bus.publish("permission.denied", tool="desktop", action="click", reason="系统级调用已关闭")
                entries = audit.read_entries()
                self.assertEqual(len(entries), 2)
                raw = (Path(tmp) / "audit.log").read_text(encoding="utf-8")
                self.assertNotIn("topsecret-123", raw)
                self.assertNotIn("sk-hidden", raw)
                self.assertIn("***", raw)
                self.assertEqual(entries[0]["event"], "tool.executed")
                self.assertEqual(entries[1]["event"], "permission.denied")
            finally:
                audit.close()

    def test_disabled_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus()
            audit = AuditLog(Path(tmp) / "audit.log", bus, enabled=False)
            bus.publish("permission.denied", tool="file", action="write", reason="x")
            self.assertFalse((Path(tmp) / "audit.log").exists())


if __name__ == "__main__":
    unittest.main()
