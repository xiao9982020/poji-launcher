"""Supervision for explicitly bundled plugin workers."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
from concurrent.futures import CancelledError, Future, InvalidStateError
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .plugin_protocol import MAX_FRAME, PROTOCOL_VERSION, decode_frame, encode_frame


class PluginUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    api_version: int
    entrypoint: str
    dependencies: tuple[str, ...]
    permissions: frozenset[str]
    capabilities: frozenset[str]
    events: tuple[str, ...] = ()
    ui: tuple[str, ...] = ()
    blocks: tuple[str, ...] = ()


class LocalProvider:
    """Lifecycle for a trusted in-process adapter owned by the launcher."""

    def __init__(self, manifest: PluginManifest):
        self.manifest = manifest
        self.running = False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def health(self) -> dict:
        return {"id": self.manifest.id, "state": "running" if self.running else "stopped",
                "failures": 0, "reason": "", "pending": 0, "mode": "core-adapter"}


@dataclass(frozen=True)
class SupervisorPolicy:
    queue_limit: int = 8
    start_timeout: float = 3.0
    stop_timeout: float = 1.0
    heartbeat_interval: float = 5.0
    heartbeat_timeout: float = 1.5
    backoff: float = 0.2
    max_failures: int = 3


@dataclass(frozen=True)
class _Work:
    capability: str
    payload: dict
    trace_id: str
    expires: float
    result: Future


class PluginSupervisor:
    """One isolated process, one in-flight request and a bounded pending queue."""

    def __init__(self, manifest: PluginManifest, command: tuple[str, ...], root: Path, *,
                 policy: SupervisorPolicy | None = None, clock=time.monotonic):
        self.manifest = manifest
        self._command = command
        self._root = root
        self._policy = policy or SupervisorPolicy()
        if self._policy.queue_limit < 1 or self._policy.max_failures < 1:
            raise ValueError("invalid plugin supervision limits")
        self._clock = clock
        self._pending: queue.Queue[_Work] = queue.Queue(self._policy.queue_limit)
        self._lock = threading.Lock()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._input: queue.Queue | None = None
        self._reader: threading.Thread | None = None
        self._state = "stopped"
        self._reason = ""
        self._failures = 0
        self._next_start = 0.0

    def health(self) -> dict:
        with self._lock:
            return {"id": self.manifest.id, "state": self._state, "failures": self._failures,
                    "reason": self._reason, "pending": self._pending.qsize(), "mode": "worker"}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._halt.clear()
            self._state = "stopped"
            self._reason = ""
            self._failures = 0
            self._next_start = 0.0
            self._thread = threading.Thread(target=self._run, name=f"poji-plugin-{self.manifest.id}", daemon=True)
            self._thread.start()

    def submit(self, capability: str, payload: dict, trace_id: str, timeout: float) -> Future:
        if capability not in self.manifest.capabilities:
            raise PluginUnavailable("插件没有声明此能力")
        result = Future()
        # Copy and validate before accepting a request so the queue has a finite byte budget.
        payload = decode_frame(encode_frame({"payload": payload}))["payload"]
        work = _Work(capability, payload, trace_id, self._clock() + timeout, result)
        with self._lock:
            if self._halt.is_set() or self._thread is None or not self._thread.is_alive():
                raise PluginUnavailable("插件未启用")
            if self._state == "circuit_open":
                raise PluginUnavailable("插件已停止自动重启")
            try:
                self._pending.put_nowait(work)
            except queue.Full as exc:
                raise PluginUnavailable("插件队列已满") from exc
        return result

    @staticmethod
    def _settle(future: Future, *, result=None, error: Exception | None = None) -> None:
        try:
            if error is None:
                future.set_result(result)
            else:
                future.set_exception(error)
        except InvalidStateError:
            # A caller may cancel while the process is returning a result.
            pass

    def _status(self, state: str, reason: str = "") -> None:
        with self._lock:
            self._state = state
            self._reason = reason

    @staticmethod
    def _read_frames(stream, incoming: queue.Queue) -> None:
        while True:
            try:
                line = stream.readline(MAX_FRAME + 1)
                message = decode_frame(line)
            except (OSError, ValueError, RecursionError) as exc:
                message = PluginUnavailable(f"插件 IPC 关闭或消息无效 ({type(exc).__name__})")
            try:
                incoming.put_nowait(message)
            except queue.Full:
                return
            if isinstance(message, Exception):
                return

    def _launch(self, deadline: float, work: _Work) -> None:
        self._status("starting")
        system = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "PATH", "LD_LIBRARY_PATH")
        env = {key: os.environ[key] for key in system if key in os.environ}
        env["PYTHONUTF8"] = "1"
        self._process = subprocess.Popen(
            self._command, cwd=self._root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._input = queue.Queue(maxsize=2)
        self._reader = threading.Thread(
            target=self._read_frames, args=(self._process.stdout, self._input), daemon=True,
            name=f"poji-ipc-{self.manifest.id}",
        )
        self._reader.start()
        self._ping(min(deadline, self._clock() + self._policy.start_timeout), work)
        self._status("running")

    def _exchange(self, capability: str, payload: dict, trace_id: str, deadline: float,
                  work: _Work | None = None) -> dict:
        if self._halt.is_set() or (work is not None and work.result.cancelled()):
            raise CancelledError("插件请求已取消")
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise TimeoutError("插件请求超时")
        request = {
            "plugin_id": self.manifest.id, "protocol_version": PROTOCOL_VERSION,
            "request_id": uuid4().hex, "trace_id": trace_id, "deadline": time.time() + remaining,
            "capability": capability, "payload": payload,
        }
        message = encode_frame(request)
        # Frames fit in a single pipe buffer and no second frame is sent before its reply.
        written = self._process.stdin.write(message)
        if written != len(message):
            raise PluginUnavailable("插件 IPC 写入不完整")
        while not self._halt.is_set() and not (work is not None and work.result.cancelled()):
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise TimeoutError("插件请求超时")
            try:
                reply = self._input.get(timeout=min(remaining, 0.05))
            except queue.Empty:
                if self._process.poll() is not None:
                    raise PluginUnavailable("插件进程已退出")
                continue
            if isinstance(reply, Exception):
                raise reply
            fields = ("plugin_id", "protocol_version", "request_id", "trace_id")
            if any(reply.get(key) != request[key] for key in fields) or ("result" in reply) == ("error" in reply):
                raise PluginUnavailable("插件 IPC 响应与请求不匹配")
            return reply
        raise CancelledError("插件请求已取消")

    def _ping(self, deadline: float, work: _Work | None = None) -> None:
        response = self._exchange("core.ping", {}, uuid4().hex, deadline, work)
        if response.get("result") != {"ready": True}:
            raise PluginUnavailable("插件心跳验证失败")

    def _dispose(self) -> None:
        proc, self._process = self._process, None
        reader, self._reader = self._reader, None
        self._input = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=self._policy.stop_timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=self._policy.stop_timeout)
        finally:
            if reader is not None:
                reader.join(self._policy.stop_timeout)
            proc.stdin.close()
            proc.stdout.close()

    def _failed(self, error: Exception) -> None:
        self._dispose()
        reason = "timeout" if isinstance(error, TimeoutError) else type(error).__name__
        with self._lock:
            self._failures += 1
            self._next_start = self._clock() + self._policy.backoff * (2 ** (self._failures - 1))
            self._reason = reason
            if self._failures >= self._policy.max_failures:
                self._state = "circuit_open"
            else:
                self._state = "degraded" if isinstance(error, TimeoutError) else "crashed"

    def _work(self, job: _Work) -> None:
        if job.result.cancelled():
            return
        if self.health()["state"] == "circuit_open":
            self._settle(job.result, error=PluginUnavailable("插件已停止自动重启"))
            return
        if job.expires <= max(self._clock(), self._next_start):
            self._settle(job.result, error=TimeoutError("插件请求在排队时已超时"))
            return
        try:
            if self._halt.wait(max(0, self._next_start - self._clock())):
                raise CancelledError("插件正在关闭")
            if self._process is not None and self._process.poll() is not None:
                raise PluginUnavailable("插件进程已退出")
            if self._process is None:
                self._launch(job.expires, job)
            reply = self._exchange(job.capability, job.payload, job.trace_id, job.expires, job)
            if not isinstance(reply.get("result"), dict) and "error" not in reply:
                raise PluginUnavailable("插件返回的数据格式无效")
        except CancelledError as exc:
            self._dispose()
            self._status("stopped")
            self._settle(job.result, error=exc)
        except (OSError, ValueError, PluginUnavailable) as exc:
            self._failed(exc)
            self._settle(job.result, error=exc)
        else:
            if "error" in reply:
                self._settle(job.result, error=PluginUnavailable("插件拒绝了请求"))
                return
            with self._lock:
                self._failures = 0
            self._settle(job.result, result=reply["result"])

    def _run(self) -> None:
        next_ping = self._clock() + self._policy.heartbeat_interval
        try:
            while not self._halt.is_set():
                try:
                    job = self._pending.get(timeout=0.05)
                except queue.Empty:
                    if self._process is not None and self._clock() >= next_ping:
                        try:
                            self._ping(self._clock() + self._policy.heartbeat_timeout)
                        except CancelledError:
                            break
                        except (OSError, ValueError, PluginUnavailable) as exc:
                            self._failed(exc)
                        next_ping = self._clock() + self._policy.heartbeat_interval
                    continue
                self._work(job)
                next_ping = self._clock() + self._policy.heartbeat_interval
        finally:
            self._dispose()
            while True:
                try:
                    work = self._pending.get_nowait()
                except queue.Empty:
                    break
                self._settle(work.result, error=CancelledError("插件已关闭"))
            self._status("stopped")

    def stop(self) -> None:
        with self._lock:
            self._halt.set()
            thread = self._thread
            if thread is not None and thread.is_alive():
                self._state = "stopping"
        if thread is not None:
            thread.join(3 * self._policy.stop_timeout + 0.25)
            if thread.is_alive():
                raise PluginUnavailable("插件未在关闭限时内退出")


class PluginManager:
    """Registry populated solely by launcher composition, independent of monitoring."""

    def __init__(self):
        self._entries: dict[str, PluginSupervisor] = {}

    def add(self, supervisor: PluginSupervisor) -> None:
        manifest = supervisor.manifest
        if manifest.id in self._entries or manifest.api_version != PROTOCOL_VERSION:
            raise ValueError("插件 ID 重复或协议版本不匹配")
        if not set(manifest.dependencies).issubset(self._entries):
            raise ValueError("插件依赖未注册")
        self._entries[manifest.id] = supervisor

    def status(self) -> list[dict]:
        return [item.health() for item in self._entries.values()]

    def start(self) -> None:
        for item in self._entries.values():
            item.start()

    def close(self) -> None:
        for item in reversed(self._entries.values()):
            item.stop()
