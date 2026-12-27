import sys
import time
import unittest
from concurrent.futures import CancelledError
from pathlib import Path

from poji.core.plugins import PluginManifest, PluginSupervisor, PluginUnavailable, SupervisorPolicy


ROOT = Path(__file__).resolve().parents[1]


class SupervisorTests(unittest.TestCase):
    def plugin(self, mode, *, max_failures=3, queue_limit=2):
        manifest = PluginManifest("test." + mode, mode, "1", 1, "test fixture", (), frozenset(), frozenset({"echo"}))
        policy = SupervisorPolicy(queue_limit=queue_limit, start_timeout=2, stop_timeout=0.5,
                                  heartbeat_interval=0.15, heartbeat_timeout=0.25, backoff=0, max_failures=max_failures)
        program = (sys.executable, "-u", str(ROOT / "tests" / "fixture_plugin_worker.py"), mode)
        plugin = PluginSupervisor(manifest, program, ROOT, policy=policy)
        plugin.start()
        self.addCleanup(plugin.stop)
        return plugin

    def wait_until(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.015)
        self.fail("supervisor state did not settle")

    def test_exit_circuit_reset_and_independent_healthy_plugin(self):
        crashing = self.plugin("exit", max_failures=2)
        healthy = self.plugin("normal")
        for attempt in range(1, 3):
            with self.assertRaises(PluginUnavailable):
                crashing.submit("echo", {}, f"fault-{attempt}", 2).result(4)
            self.assertEqual(crashing.health()["failures"], attempt)
            self.assertEqual(healthy.submit("echo", {}, "good", 2).result(4)["text"], "fixture")
        self.assertEqual(crashing.health()["state"], "circuit_open")
        with self.assertRaises(PluginUnavailable):
            crashing.submit("echo", {}, "no-infinite-restarts", 2)
        crashing.stop()
        crashing.start()
        self.assertEqual(crashing.health()["failures"], 0)
        with self.assertRaises(PluginUnavailable):
            crashing.submit("echo", {}, "after-reset", 2).result(4)

    def test_hang_is_bounded_and_closes_child(self):
        hanging = self.plugin("hang")
        future = hanging.submit("echo", {}, "hang", 1)
        self.wait_until(lambda: hanging.health()["state"] == "running")
        child = hanging._process
        with self.assertRaises(TimeoutError):
            future.result(4)
        self.assertIsNotNone(child.poll())
        self.assertEqual(hanging.health()["state"], "degraded")

    def test_heartbeat_loss_is_detected_when_idle(self):
        plugin = self.plugin("lost_heartbeat")
        self.assertEqual(plugin.submit("echo", {}, "ok", 2).result(4)["text"], "fixture")
        child = plugin._process
        self.wait_until(lambda: plugin.health()["state"] == "degraded")
        self.assertIsNotNone(child.poll())

    def test_malformed_ipc_and_unregistered_capabilities_are_rejected(self):
        plugin = self.plugin("invalid")
        with self.assertRaises(PluginUnavailable):
            plugin.submit("unknown", {}, "denied", 1)
        with self.assertRaises(ValueError):
            plugin.submit("echo", {"large": "s" * 4096}, "large", 1)
        with self.assertRaises(PluginUnavailable):
            plugin.submit("echo", {}, "invalid", 2).result(4)
        self.assertEqual(plugin.health()["state"], "crashed")
        self.assertIsNone(plugin._process)

    def test_queue_limit_cancellation_and_stop_reclaim_pending_work(self):
        plugin = self.plugin("hang", queue_limit=1)
        active = plugin.submit("echo", {}, "in-flight", 10)
        self.wait_until(lambda: plugin.health()["state"] == "running")
        child = plugin._process
        queued = plugin.submit("echo", {}, "queued", 10)
        with self.assertRaises(PluginUnavailable):
            plugin.submit("echo", {}, "too-many", 10)
        self.assertTrue(queued.cancel())
        plugin.stop()
        with self.assertRaises(CancelledError):
            active.result(4)
        self.assertTrue(queued.cancelled())
        self.assertFalse(plugin._thread.is_alive())
        self.assertIsNotNone(child.poll())
        self.assertEqual(plugin.health()["state"], "stopped")
