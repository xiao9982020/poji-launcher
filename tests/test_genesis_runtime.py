import copy
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app
from poji.core.agent import AgentBusy, AgentRuntime
from poji.core.capabilities import Caller, Capability, CapabilityGateway, Schema
from poji.core.director_worker import DIRECTOR_ID
from poji.core.events import EventBus
from poji.core.permissions import PermissionDenied
from poji.core.runtime import CoreRuntime
from poji.core.state import MemoryStore, StateConflict, StateEngine, StateKey
from poji.core.tasks import TaskScheduler


class CoreContractTests(unittest.TestCase):
    def test_active_session_ownership_and_cooperative_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus()
            agent = AgentRuntime(StateEngine(Path(tmp) / "core.sqlite3"), bus, CapabilityGateway(bus))
            agent.start()
            try:
                with agent.process("xia", "shared", "chat") as first:
                    with self.assertRaises(AgentBusy), agent.process("xia", "shared", "chat"):
                        self.fail("duplicate session was accepted")
                    with agent.process("xiaoyi", "SHARED?", "chat") as other:
                        self.assertTrue(other.detached)
                        self.assertNotEqual(other.session, first.session)
                        self.assertTrue(agent.cancel(other.trace))
                        self.assertTrue(other.cancelled.is_set())
                        self.assertFalse(first.cancelled.is_set())
            finally:
                agent.stop()

    def test_envelope_deduplication_replay_and_recursive_limit(self):
        bus = EventBus()
        gateway = CapabilityGateway(bus)
        calls = []
        gateway.register(Capability(
            "test.local", "test", 1, "test.write", Schema({}), Schema({"ok": bool}), "local_state", 1,
            lambda payload, trace, timeout: calls.append(trace) or {"ok": True},
        ))
        caller = Caller("local-user", frozenset({"test.write"}))
        observed = []

        def replay_only(event):
            if observed:
                with self.assertRaises(PermissionDenied):
                    gateway.invoke("test.local", {}, caller)
            observed.append(event.as_dict())

        bus.subscribe_event("sample", replay_only, observe_replay=True)
        bus.subscribe_event("sample", lambda event: gateway.invoke("test.local", {}, caller, trace_id=event.trace_id))
        self.assertTrue(bus.emit("sample", "test", {"value": 1}, trace_id="trace", event_id="first"))
        self.assertFalse(bus.emit("sample", "test", {}, event_id="first"))
        self.assertTrue(bus.replay("first"))
        self.assertEqual(calls, ["trace"])
        self.assertEqual(observed[0], observed[1])
        self.assertEqual(observed[0]["schema_version"], 1)
        recursive = []

        def recurse(event):
            recursive.append(event.event_id)
            bus.emit("recurse", "test", {})

        bus.subscribe_event("recurse", recurse)
        self.assertTrue(bus.emit("recurse", "test", {}))
        self.assertEqual(len(recursive), 8)
        self.assertEqual(bus.errors, 0)

    def test_bounded_queue_and_subscriber_failure_do_not_block_healthy_handler(self):
        bus = EventBus(queue_limit=1)
        delivered = []

        def overload(event):
            self.assertTrue(bus.emit("next", "test", {}))
            self.assertFalse(bus.emit("overflow", "test", {}))
            raise ValueError("subscriber fault")

        bus.subscribe_event("begin", overload)
        bus.subscribe_event("*", lambda event: delivered.append(event.event_type))
        with self.assertLogs("poji.events", level="WARNING"):
            bus.emit("begin", "test", {})
        self.assertEqual(delivered, ["begin", "next"])
        self.assertEqual(bus.dropped, 1)
        self.assertEqual(bus.errors, 1)

    def test_versioned_state_and_memory_are_scoped_and_persistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            state = StateEngine(path)
            key = StateKey("character", "a", "progress")
            self.assertEqual(state.put(key, 2, expected_version=0).version, 1)
            with self.assertRaises(StateConflict):
                state.put(key, 3, expected_version=0)
            with self.assertRaises(ValueError):
                state.put(key, "wrong type")
            state.put(StateKey("story", "a", "progress"), "simulated")
            memory = MemoryStore(state)
            item = memory.write("character", "a", "1", "Research note", "user")
            self.assertEqual(memory.search("character", "b"), [])
            self.assertEqual(memory.search("character", "a", "note")[0][1].value["source"], "user")
            reopened = StateEngine(path)
            self.assertEqual(reopened.get(key).value, 2)
            self.assertEqual(reopened.get(StateKey("story", "a", "progress")).value, "simulated")
            MemoryStore(reopened).delete("character", "a", "1", expected_version=item.version)
            self.assertEqual(memory.search("character", "a"), [])

    def test_pause_restart_interval_and_bounded_feedback_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "core.sqlite3"
            now = 1000
            attempts = []

            def broken_feedback(*arguments):
                attempts.append(arguments)
                result = Future()
                result.set_exception(TimeoutError())
                return result

            def setup(bus):
                return TaskScheduler(StateEngine(db), bus, broken_feedback, clock=lambda: now)

            def get(scheduler):
                return scheduler.list()[0]

            payload = {"id": "interval-1", "character_id": "xia", "title": "喝水", "mode": "interval",
                       "due_at": 1001, "period": 60}
            bus = EventBus()
            scheduler = setup(bus)
            task = scheduler.create(payload, "create")
            self.assertEqual(scheduler.create(payload, "duplicate"), task)
            with self.assertRaises(StateConflict):
                scheduler.create({**payload, "due_at": 1100}, "conflict")
            change = {"id": task["id"], "occurrence": 1}
            scheduler.change({**change, "action": "pause"}, "pause")
            scheduler.close()
            now = 1010
            after = setup(bus)
            after.tick()
            self.assertEqual(get(after)["status"], "paused")
            after.change({**change, "action": "resume"}, "resume")
            after.tick()
            after.tick()
            self.assertEqual(get(after)["status"], "ready")
            self.assertEqual(sum(event.event_type == "task.reminder_ready" for event in bus.recent()), 1)
            done = after.change({**change, "action": "complete"}, "complete")
            self.assertEqual(done["occurrence"], 2)
            self.assertEqual(done["due_at"], 1061)
            self.assertEqual(after.change({**change, "action": "complete"}, "again"), done)
            after.tick()
            after.close()
            now = 1012
            reopened = setup(bus)
            reopened.tick()
            reopened.tick()
            self.assertEqual(len(attempts), 2)
            self.assertEqual(get(reopened)["feedback_state"], "fallback")
            reopened.change({"id": task["id"], "occurrence": 2, "action": "cancel"}, "cancel")
            now = 1111
            reopened.tick()
            self.assertEqual(get(reopened)["status"], "cancelled")
            reopened.close()


class CoreHttpTests(unittest.TestCase):
    def setUp(self):
        resources = ExitStack()
        self.addCleanup(resources.close)
        self.data = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        self.bus = EventBus()
        self.server = app.PojiHTTPServer(("127.0.0.1", 0), app.Handler)
        self.server.core = CoreRuntime(self.data, app.APP_ROOT, self.bus, app.load_character,
                                       tool_registry=app.TOOL_REGISTRY, run_blocks=app.ADVANCED_ENGINE.run)
        self.server.core.start()
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.core.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, *, authorized=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        headers = {"X-Poji-Core": "1"} if authorized else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
            if authorized:
                headers["Origin"] = f"http://127.0.0.1:{self.server.server_port}"
        try:
            conn.request("GET" if body is None else "POST", path,
                         json.dumps(body).encode("utf-8") if body is not None else None, headers)
            reply = conn.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            conn.close()

    def wait_for(self, condition):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            status, response = self.request("/api/core/tasks")
            self.assertEqual(status, 200)
            if condition(response):
                return response
            time.sleep(0.05)
        self.fail(f"runtime transition did not finish: {response!r}")

    def test_reminder_http_completion_reaches_the_official_worker_and_is_idempotent(self):
        payload = {"id": "http-task-1", "title": "仅本机记录的标题", "character_id": "xia",
                   "mode": "once", "due_at": int(time.time())}
        self.assertEqual(self.request("/api/core/tasks", authorized=False)[0], 403)
        unauth = self.request("/api/core/tasks", payload, authorized=False)
        self.assertEqual(unauth[0], 403)
        self.assertEqual(self.request("/api/core/tasks", payload)[0], 200)
        self.wait_for(lambda r: r["tasks"][0]["status"] == "ready")
        change = {"id": payload["id"], "occurrence": 1, "action": "complete"}
        self.assertEqual(self.request("/api/core/tasks", change)[0], 200)
        self.assertEqual(self.request("/api/core/tasks", change)[0], 200)
        done = self.wait_for(lambda r: r["tasks"][0]["feedback_state"] == "ready")
        self.assertEqual(done["tasks"][0]["feedback_emotion"], "开心")
        self.assertEqual(done["plugins"][0]["state"], "running")
        self.assertEqual(sum(event.event_type == "task.completed" for event in self.bus.recent()), 1)
        self.assertNotIn(payload["title"], (self.data / "core-audit.log").read_text(encoding="utf-8"))
        self.assertIsNotNone(self.server.core.state.get(StateKey("character", "xia", f"task:{payload['id']}")))

    def test_chat_a_b_share_neither_session_nor_role_trigger(self):
        for role in ("xia", "xiaoyi"):
            status, _ = self.request("/api/core/tasks", {
                "id": "event-task-" + role, "title": "回复后提醒", "character_id": role, "mode": "event",
            })
            self.assertEqual(status, 200)
        settings = copy.deepcopy(app.DEFAULT_SETTINGS)
        settings["models"]["chat"]["api_key"] = "local-test"
        settings["models"]["roles"] = {"xia": {"model": "role-x", "api_key": "ignored-profile-value"}}
        settings["behavior"].update({"ai_director": False, "character_widget_control": False, "save_history": True})
        settings["local_tools"]["enabled"] = False
        observed = []

        def complete(config, messages, max_tokens=None, temperature=None):
            observed.append((config, messages))
            return '{"reply":"好的","emotion":"平静","expression":"normal"}'

        patches = {"SESSION_DIR": self.data / "sessions", "STORY_DIR": self.data / "stories"}
        with patch.multiple(app, **patches), patch.object(app, "load_settings", return_value=settings), \
                patch.object(app, "chat_completion", side_effect=complete):
            status, turn_a = self.request("/api/chat", {"character_id": "xia", "message": "PRIVATE_ROLE_A_109"})
            self.assertEqual(status, 200)
            snapshot = self.server.core.snapshot()
            self.assertEqual({task["character_id"]: task["status"] for task in snapshot["tasks"]},
                             {"xia": "ready", "xiaoyi": "waiting"})
            status, turn_b = self.request("/api/chat", {
                "character_id": "xiaoyi", "message": "角色 B 内容", "session_id": turn_a["session_id"],
                "history": [{"role": "user", "content": "PRIVATE_ROLE_A_109"}],
            })
            self.assertEqual(status, 200)
            self.assertNotEqual(turn_a["session_id"], turn_b["session_id"])
            self.assertEqual(app.load_session(turn_a["session_id"])["character_id"], "xia")
            self.assertEqual(app.load_session(turn_b["session_id"])["character_id"], "xiaoyi")
            self.assertEqual(len(observed), 2)
            self.assertEqual(observed[0][0]["model"], "role-x")
            self.assertEqual(observed[0][0]["api_key"], "local-test")
            self.assertNotIn("PRIVATE_ROLE_A_109", json.dumps(observed[1][1]))
            self.assertNotIn("roles", app.public_settings(settings)["models"])
        self.assertNotIn("PRIVATE_ROLE_A_109", (self.data / "core-audit.log").read_text(encoding="utf-8"))

    def test_director_plugin_http_lifecycle_preserves_chat_and_other_plugin(self):
        route = "/api/core/plugins"
        status, initial = self.request(route)
        self.assertEqual(status, 200)
        self.assertEqual({plugin["id"] for plugin in initial["plugins"]},
                         {"poji.director", "poji.task-director", "poji.local-tools", "poji.blocks"})
        self.assertEqual(self.request(route, authorized=False)[0], 403)
        self.assertEqual(self.request(route, {"id": "custom.plugin", "action": "install"})[0], 404)
        config = copy.deepcopy(app.DEFAULT_SETTINGS)
        config["models"]["chat"]["api_key"] = "local-test-only"
        config["behavior"].update({"ai_director": True, "save_history": False, "character_widget_control": False})
        config["local_tools"]["enabled"] = False
        calls = []

        def complete(settings, messages, max_tokens=None, temperature=None):
            calls.append(max_tokens)
            if max_tokens == 260:
                return '{"emotion":"开心","expression":"happy","background":{"action":"switch","id":"unavailable"}}'
            return '{"reply":"欢迎回来","emotion":"平静","expression":"normal"}'

        def chat():
            status, data = self.request("/api/chat", {"character_id": "xia", "message": "你好"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["reply"], "欢迎回来")
            self.assertNotEqual(data.get("scene"), "unavailable")
            return data["expression"]

        def change(action):
            status, result = self.request(route, {"id": DIRECTOR_ID, "action": action})
            self.assertEqual(status, 200, result)
            return result["plugin"]

        with patch.object(app, "load_settings", return_value=config), patch.object(app, "chat_completion", side_effect=complete), \
                patch.object(app, "current_environment", return_value=""):
            self.assertEqual(chat(), "happy")
            self.assertTrue(change("stop")["enabled"])
            self.assertEqual(chat(), "normal")
            self.assertTrue(change("restart")["available"])
            self.assertEqual(chat(), "happy")
            self.assertFalse(change("disable")["enabled"])
            self.assertEqual(chat(), "normal")
            self.assertFalse(change("uninstall")["installed"])
            self.assertEqual(chat(), "normal")
            self.assertEqual(change("install")["enabled"], False)
            self.assertEqual(chat(), "normal")
            self.assertTrue(change("enable")["enabled"])
            self.assertEqual(chat(), "happy")
            self.assertEqual(calls.count(260), 3)
            worker = self.server.core.manager._workers[DIRECTOR_ID]
            change("stop")
            with patch.object(worker, "_command", (sys.executable, "-u", str(app.APP_ROOT / "tests" / "fixture_plugin_worker.py"), "hang")):
                change("restart")
                self.assertEqual(chat(), "normal")
                self.assertEqual(worker.health()["state"], "degraded")
            other = next(item for item in self.server.core.plugin_snapshot()["plugins"] if item["id"] == "poji.task-director")
            self.assertTrue(other["available"])
            task = {"id": "director-isolation", "title": "独立待办", "character_id": "xia", "mode": "once",
                    "due_at": int(time.time())}
            self.assertEqual(self.request("/api/core/tasks", task)[0], 200)
            self.assertEqual(self.request("/api/core/tasks", {
                "id": task["id"], "occurrence": 1, "action": "complete",
            })[0], 200)
            feedback = self.wait_for(lambda data: data["tasks"][0]["feedback_state"] == "ready")
            self.assertEqual(feedback["tasks"][0]["feedback_emotion"], "开心")
        self.assertNotIn("local-test-only", (self.data / "core-audit.log").read_text(encoding="utf-8"))

    def test_official_count_block_is_role_scoped_and_obeys_plugin_lifecycle(self):
        for role in ("xia", "xiaoyi"):
            self.assertEqual(self.request("/api/core/tasks", {
                "id": "scoped-count-" + role, "title": "角色专属提醒", "character_id": role,
                "mode": "once", "due_at": int(time.time()),
            })[0], 200)
        self.wait_for(lambda snapshot: all(task["status"] == "ready" for task in snapshot["tasks"]))
        with patch.object(app, "load_character", return_value={
            "id": "xia", "name": "小夏", "advanced": {"enabled": True, "blocks": [
                {"type": "action_task_ready_count"}, {"type": "action_say", "text": "数量={{result}}"},
            ]},
        }):
            route = "/api/advanced/run"
            payload = {"character_id": "xia"}
            status, result = self.request(route, payload)
            self.assertEqual(status, 200, result)
            self.assertEqual(result["advanced"]["say"], ["数量=1"])
            self.assertEqual(self.request("/api/core/plugins", {"id": "poji.task-director", "action": "disable"})[0], 200)
            status, result = self.request(route, payload)
            self.assertEqual(status, 200, result)
            self.assertFalse(result["advanced"]["logs"][0]["ok"])
            self.assertEqual(result["advanced"]["say"], ["数量="])
            self.assertEqual(self.request("/api/core/plugins", {"id": "poji.blocks", "action": "disable"})[0], 200)
            self.assertEqual(self.request(route, payload)[0], 503)

    def test_local_adapter_passes_existing_file_gate_and_stops_when_disabled(self):
        root = self.data / "allowed"
        root.mkdir()
        (root / "note.txt").write_text("admitted test", encoding="utf-8")
        settings = {"local_tools": {"root": str(root), "allow_any_path": False}}
        adapters = self.server.core.adapters

        def read(path):
            return app.LOCAL_TOOLS.execute_actions(
                [{"tool": "file", "action": "read", "path": path}], settings, dispatch=adapters.tool,
            )[0]

        self.assertTrue(read("note.txt")["ok"])
        self.assertFalse(read("../outside.txt")["ok"])
        approved = [event for event in self.bus.recent() if event.event_type == "capability.authorized"
                    and event.payload.get("capability") == "legacy.tool.file"]
        self.assertEqual(len(approved), 1)
        batch = app.LOCAL_TOOLS.execute_actions(
            [{"tool": "file", "action": "read", "path": path} for path in ("../outside.txt", "note.txt")],
            settings, dispatch=adapters.tool,
        )
        self.assertEqual(len(batch), 1)
        self.assertFalse(batch[0]["ok"])
        self.assertEqual(self.request("/api/core/plugins", {"id": "poji.local-tools", "action": "disable"})[0], 200)
        self.assertFalse(read("note.txt")["ok"])
