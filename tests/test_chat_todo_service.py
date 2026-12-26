import http.client
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import app
from chat_todo_service import ChatTodoService


class ChatTodoProbeTests(unittest.TestCase):
    def test_connect_timeout_leaves_port_available_for_startup(self):
        service = ChatTodoService(Path("."))
        with patch("chat_todo_service.http.client.HTTPConnection") as connection:
            connection.return_value.connect.side_effect = TimeoutError
            self.assertIsNone(service._probe("http://127.0.0.1:8765"))

    def test_response_timeout_does_not_start_over_existing_listener(self):
        service = ChatTodoService(Path("."))
        with patch("chat_todo_service.http.client.HTTPConnection") as connection:
            connection.return_value.getresponse.side_effect = TimeoutError
            self.assertEqual(service._probe("http://127.0.0.1:8765")["state"], "blocked")

    def test_launcher_requires_same_origin_before_connecting(self):
        with app.PojiHTTPServer(("127.0.0.1", 0), app.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                with patch.object(app.CHAT_TODO, "ensure", return_value={"ok": True}) as ensure:
                    with self.subTest(origin="missing"):
                        status, _ = self._connect_todo(server.server_port, {})
                        self.assertEqual(status, 403)
                        ensure.assert_not_called()
                    with self.subTest(origin="same"):
                        status, payload = self._connect_todo(
                            server.server_port, {"Origin": origin, "X-Poji-Chat-Todo": "1"},
                        )
                        self.assertEqual(status, 200)
                        self.assertEqual(payload, {"ok": True})
                        ensure.assert_called_once_with(origin, server.server_port, True)
            finally:
                server.shutdown()
                thread.join(5)

    def _connect_todo(self, port, headers):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(
                "POST", "/api/chat-todo/connect", body=json.dumps({"retry": True}),
                headers={"Content-Type": "application/json", **headers},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()
