import json
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app
from poji.core.edge_sim import EdgeSimulator
from poji.core.events import EventBus
from poji.core.genesis import GenesisService
from poji.core.permissions import PermissionDenied
from poji.core.runtime import CoreRuntime
from poji.core.state import StateEngine
from poji.core.workspaces import template, validate_schema
from poji.core.workflows import EXAMPLE


@contextmanager
def server(handler):
    http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}"
    finally:
        http.shutdown()
        http.server_close()
        thread.join(2)


class JSONHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, status=200):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def payload(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))


class GenesisTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.core = CoreRuntime(self.directory, app.APP_ROOT, EventBus(), app.load_character)
        self.stack.callback(self.core.close)
        self.cloud_calls = []

        def cloud(config, messages, budget, temperature):
            self.cloud_calls.append(config.get("model"))
            return json.dumps(template("提案"))

        self.service = GenesisService(self.core, app.list_characters, app.load_character,
                                      lambda: {"models": {"chat": {"model": "test-cloud", "api_key": "fixture"}}},
                                      cloud, app.APP_ROOT)
        self.core.start()

    def call(self, area, body, expected=200):
        status, payload = self.service.handle(area, body, write=True)
        self.assertEqual(status, expected, payload)
        return payload

    def test_workspace_requires_validated_layout_and_approval(self):
        schema = template()
        with self.assertRaises(ValueError):
            validate_schema({**schema, "components": [{"type": "text", "html": "<img>"}]})
        self.call("workspaces", {"op": "save", "schema": schema}, 403)
        self.call("workspaces", {"op": "propose", "request": "管理项目"}, 403)
        self.assertEqual(self.cloud_calls, [])
        proposal = self.call("workspaces", {"op": "propose", "authorize_model": True, "request": "管理项目"})["schema"]
        self.assertEqual(proposal["title"], "提案")
        saved = self.call("workspaces", {"op": "save", "schema": schema, "confirmed": True})
        self.assertEqual(saved["revision"], 1)
        self.call("workspaces", {"op": "save", "schema": schema, "confirmed": True}, 409)
        key = schema["workspace_id"]
        self.call("workspaces", {"op": "action", "id": key, "action": "note.add",
                                 "payload": {"id": "note-1", "text": "修改主题后保留"}})
        second = self.call("workspaces", {"op": "save", "schema": {**schema, "theme": "ink"},
                                         "revision": 1, "confirmed": True})
        self.assertEqual(second["revision"], 2)
        self.assertEqual(self.call("workspaces", {"op": "data", "id": key})["notes"][0]["text"], "修改主题后保留")
        self.assertEqual(len(self.call("workspaces", {"op": "history", "id": key})["versions"]), 2)
        self.call("workspaces", {"op": "save", "schema": schema, "revision": 2, "confirmed": True})
        self.assertEqual(self.call("workspaces", {"op": "history", "id": key})["versions"][0]["schema"]["theme"], "aero")

    def test_approved_workflow_records_completion_once_then_stops_when_disabled(self):
        schema = template()
        key = schema["workspace_id"]
        self.call("workspaces", {"op": "save", "schema": schema, "confirmed": True})
        self.call("workflows", {"op": "save", "id": key, "schema": EXAMPLE}, 403)
        result = self.call("workflows", {"op": "save", "id": key, "schema": EXAMPLE, "confirmed": True})
        self.assertFalse(result["enabled"])
        self.call("workflows", {"op": "toggle", "id": key, "revision": 1, "enabled": True, "confirmed": True})

        def perform(task):
            self.call("workspaces", {"op": "action", "id": key, "action": "task.create", "payload": {
                "id": task, "character_id": "xia", "title": "核对交付物", "mode": "once", "due_at": int(time.time())}})
            for _ in range(2):
                self.call("workspaces", {"op": "action", "id": key, "action": "task.change", "payload": {
                    "id": task, "action": "complete", "occurrence": 1}})

        perform("project-demo-1")
        result = self.call("workflows", {"op": "status", "id": key})
        self.assertEqual((result["milestones"], len(result["facts"])), (1, 1))
        self.call("workflows", {"op": "toggle", "id": key, "revision": 2, "enabled": False, "confirmed": True})
        perform("project-demo-2")
        result = self.call("workflows", {"op": "status", "id": key})
        self.assertEqual((result["milestones"], len(result["facts"])), (1, 1))

    def test_device_worker_and_durable_idempotency_with_ha_fixture(self):
        fixture = {"value": "off", "writes": 0}

        class HA(JSONHandler):
            def do_GET(self):
                self.reply({"entity_id": "light.fixture", "state": fixture["value"]})

            def do_POST(self):
                self.assert_payload = self.payload()
                if self.path != "/api/services/light/turn_on" or self.assert_payload != {"entity_id": "light.fixture"}:
                    return self.reply({}, 400)
                fixture.update(value="on", writes=fixture["writes"] + 1)
                self.reply([])

        with server(HA) as origin:
            self.service.devices.path.write_text(json.dumps({
                "enabled": True, "home_assistant": {"origin": origin, "token": "test"},
                "devices": [{"id": "desk", "entity": "light.fixture", "manual_control": True}],
            }), encoding="utf-8")
            command = {"op": "set", "id": "desk", "on": True, "command": "fixture-command-1"}
            self.call("devices", command, 403)
            result = self.call("devices", {**command, "confirmed": True})["result"]
            self.assertEqual(result["status"], "confirmed")
            self.assertEqual(self.call("devices", {**command, "confirmed": True})["result"]["status"], "confirmed")
            self.assertEqual(fixture["writes"], 1)
            self.call("devices", {"op": "observe", "id": "desk"})
            self.assertEqual(self.service.devices.cached_reading("desk"), "on")
            self.call("devices", {"op": "stop", "confirmed": True})
            self.call("devices", {**command, "command": "fixture-command-2", "confirmed": True}, 403)

    def test_compute_mode_never_sends_local_requests_to_cloud(self):
        hits = []

        class Model(JSONHandler):
            def do_POST(self):
                hits.append((self.path, self.payload()))
                self.reply({"choices": [{"message": {"content": "本地"}}], "usage": {"total_tokens": 3}})

        router = self.service.compute
        messages = [{"role": "user", "content": "示例"}]
        config = {"model": "cloud-fixture"}
        self.assertTrue(router.run(config, messages))
        self.assertEqual(len(self.cloud_calls), 1)
        self.call("compute", {"op": "configure", "mode": "local", "budget": 256, "fallback": False, "confirmed": True})
        with self.assertRaises(RuntimeError):
            router.run(config, messages)
        self.assertEqual(len(self.cloud_calls), 1)
        with server(Model) as node:
            (self.directory / "compute.local.json").write_text(json.dumps([
                {"id": "offline", "url": "http://127.0.0.1:1/v1", "approved": True, "model": "test"},
                {"id": "working", "url": node + "/v1", "approved": True, "model": "local-test"},
            ]), encoding="utf-8")
            self.assertEqual(router.run(config, messages, 600), "本地")
            self.assertEqual(hits[0][0], "/v1/chat/completions")
            self.assertEqual(hits[0][1]["max_tokens"], 256)
            recent = router.status()["recent"][0]
            self.assertEqual((recent["attempt"], recent["node"], recent["usage_tokens"]), (2, "working", 3))
            self.call("compute", {"op": "configure", "mode": "hybrid", "budget": 256, "fallback": False, "confirmed": True})
            self.call("compute", {"op": "role-route", "role": "xia", "route": "local", "confirmed": True})
            self.assertEqual(router.run({**config, "_poji_role": "xia"}, messages), "本地")
            self.assertEqual(len(self.cloud_calls), 1)
            self.call("compute", {"op": "revoke", "id": "working", "confirmed": True})
            self.call("compute", {"op": "configure", "mode": "local", "budget": 256, "fallback": False, "confirmed": True})
            with self.assertRaises(RuntimeError):
                router.run(config, messages)
        self.assertEqual(len(self.cloud_calls), 1)
        self.call("compute", {"op": "configure", "mode": "hybrid", "budget": 800, "fallback": False, "confirmed": True})
        self.assertTrue(router.run(config, messages))
        self.assertEqual(len(self.cloud_calls), 2)

    def test_simulated_edge_expiry_dedup_and_restart(self):
        now = [1800000000]
        sim = EdgeSimulator(self.core.state, lambda: now[0])
        sim.update({"op": "deploy", "confirmed": True, "rule": {"schema_version": 1, "threshold": 25, "expires": now[0] + 10}})
        result = sim.update({"op": "sample", "value": 30, "sample": "one"})
        self.assertTrue(result["simulated"] and result["state"]["output"])
        self.assertEqual(sim.update({"op": "sample", "value": 0, "sample": "one"}), result)
        now[0] += 11
        reopened = EdgeSimulator(StateEngine(self.core.state.path), lambda: now[0])
        self.assertFalse(reopened.update({"op": "sample", "value": 30, "sample": "two"})["state"]["output"])

    def test_cancelled_or_changed_policy_drops_late_compute_results(self):
        router = self.service.compute
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                started, release = threading.Event(), threading.Event()
                result = []

                def model(*args):
                    started.set()
                    release.wait(3)
                    return "过期结果"

                def chat():
                    try:
                        result.append(router.run({}, [{"role": "user", "content": "占位"}]))
                    except PermissionDenied:
                        result.append("discarded")

                with patch.object(router, "cloud", side_effect=model):
                    thread = threading.Thread(target=chat)
                    thread.start()
                    try:
                        self.assertTrue(started.wait(3))
                        if cancel:
                            task = router.status()["active"][0]["task_id"]
                            self.call("compute", {"op": "cancel", "id": task})
                        else:
                            self.call("compute", {"op": "configure", "mode": "local", "budget": 256,
                                                 "fallback": False, "confirmed": True})
                    finally:
                        release.set()
                        thread.join(4)
                self.assertEqual(result, ["discarded"])
                self.assertEqual(router.status()["recent"][0]["status"], "cancelled")
