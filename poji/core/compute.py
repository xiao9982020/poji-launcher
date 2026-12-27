"""Task-level OpenAI-compatible routing with explicit scope and bounded admission."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import ipaddress
import json
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from .device_worker import NoRedirect
from .events import CURRENT_TRACE
from .permissions import PermissionDenied
from .state import StateConflict, StateKey

MODES = ("cloud", "hybrid", "local")
PREFS = StateKey("global", "compute", "preferences")
MAX_INFLIGHT = 6
DEFAULT_POLICY = {"mode": "cloud", "fallback": False, "budget": 4096, "revoked": [], "roles": {}}


@dataclass(frozen=True)
class Node:
    id: str
    url: str
    model: str
    scope: str
    token: str
    vision: bool


class ComputeRouter:
    def __init__(self, state, settings, events, cloud):
        self.state = state
        self.settings = settings
        self.events = events
        self.cloud = cloud
        self._lock = threading.Lock()
        self._active = {}
        self._history = deque(maxlen=50)
        self._samples = {}

    @property
    def policy(self):
        saved = self.state.get(PREFS)
        return {**DEFAULT_POLICY, **(saved.value if saved else {})}

    def nodes(self):
        path = self.state.path.parent / "compute.local.json"
        if not path.is_file():
            return []
        with path.open("rb") as stream:
            content = stream.read(32769)
        if len(content) > 32768:
            raise ValueError("算力节点配置超过 32 KB")
        rows = json.loads(content)
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("最多可登记八个算力节点")
        result = []
        revoked = self.policy["revoked"]
        for row in rows:
            if not isinstance(row, dict) or row.get("approved") is not True:
                continue
            key, url, model = (row[name] for name in ("id", "url", "model"))
            if any(not isinstance(x, str) or not 0 < len(x) <= 160 for x in (key, url, model)):
                raise ValueError("算力节点字段无效")
            if key in revoked:
                continue
            parsed = urlsplit(url)
            address = ipaddress.ip_address(parsed.hostname)
            if (parsed.scheme not in {"http", "https"} or parsed.path.rstrip("/") != "/v1" or parsed.username
                    or parsed.password or parsed.query or parsed.fragment):
                raise ValueError("节点须填写 IP 地址和 /v1 兼容端点")
            scope = "loopback" if address.is_loopback else "lan"
            private = any(address in ipaddress.ip_network(cidr)
                          for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
            token = row.get("token") or ""
            if not isinstance(token, str) or any(c in token for c in "\r\n"):
                raise ValueError("节点凭据无效")
            if (scope == "lan" and (not private or parsed.scheme != "https" or not token)
                    or "cloud" in model.casefold() or any(node.id == key for node in result)):
                raise ValueError("LAN 节点需要私网 TLS 和独立凭据。请选择本地模型。")
            result.append(Node(key, url.rstrip("/"), model, scope, token, row.get("vision") is True))
        return result

    def status(self):
        with self._lock:
            active = [dict(item) for item in self._active.values()]
            history = list(self._history)
            samples = dict(self._samples)
        error = ""
        try:
            nodes = self.nodes()
        except (ValueError, TypeError, KeyError) as exc:
            nodes, error = [], str(exc)
        return {"policy": self.policy, "active": active, "recent": history, "configuration_error": error,
                "cloud_configured": bool(self.settings()["models"]["chat"].get("api_key")),
                "nodes": [{"id": n.id, "scope": n.scope, "model": n.model, "vision": n.vision,
                           "last_result": samples.get(n.id)} for n in nodes]}

    def operate(self, body):
        if body is None:
            return self.status()
        op = body.get("op")
        if op == "configure":
            if body.get("confirmed") is not True:
                raise PermissionDenied("请确认切换算力策略")
            mode, budget, fallback = body.get("mode"), body.get("budget"), body.get("fallback")
            if mode not in MODES or type(budget) is not int or not 128 <= budget <= 32768 or type(fallback) is not bool:
                raise ValueError("算力模式或预算无效")
            with self._lock:
                current = self.state.get(PREFS)
                prefs = dict(current.value if current else self.policy)
                prefs.update(mode=mode, budget=budget, fallback=fallback)
                self.state.put(PREFS, prefs, expected_version=current.version if current else 0)
            return self.status()
        if op == "cancel":
            task = body.get("id")
            if not isinstance(task, str):
                raise ValueError("任务编号无效")
            with self._lock:
                if task in self._active:
                    self._active[task]["cancelled"] = True
            return self.status()
        if op == "role-route":
            role, route = body.get("role"), body.get("route")
            if (not isinstance(role, str) or not 0 < len(role) <= 100 or route not in ("default", "local")
                    or body.get("confirmed") is not True):
                raise ValueError("请选择角色并确认本地推理偏好")
            with self._lock:
                previous = self.state.get(PREFS)
                prefs = self.policy
                roles = dict(prefs["roles"])
                if route == "local":
                    if len(roles) >= 100 and role not in roles:
                        raise ValueError("角色偏好已达上限")
                    roles[role] = route
                else:
                    roles.pop(role, None)
                self.state.put(PREFS, {**prefs, "roles": roles}, expected_version=previous.version if previous else 0)
            return self.status()
        if op == "revoke":
            key = body.get("id")
            if not isinstance(key, str) or key not in {node.id for node in self.nodes()} or body.get("confirmed") is not True:
                raise PermissionDenied("请选择已登记节点并确认撤销")
            with self._lock:
                current = self.state.get(PREFS)
                prefs = dict(current.value if current else self.policy)
                prefs["revoked"] = sorted(set(prefs["revoked"]) | {key})
                self.state.put(PREFS, prefs, expected_version=current.version if current else 0)
            return self.status()
        if op == "test":
            key = body.get("id")
            node = next((node for node in self.nodes() if node.id == key), None)
            if node is None:
                raise LookupError("节点不存在")
            self.run({}, [{"role": "user", "content": "仅回复 OK"}], 32, 0, prefer_local=True, node_id=node.id)
            return self.status()
        raise ValueError("未知算力操作")

    @staticmethod
    def _transport(node, messages, budget, temperature, timeout):
        headers = {"Content-Type": "application/json"}
        if node.token:
            headers["Authorization"] = "Bearer " + node.token
        payload = json.dumps({"model": node.model, "messages": messages, "max_tokens": budget,
                              "temperature": temperature if temperature is not None else 0.7, "stream": False},
                             ensure_ascii=False).encode("utf-8")
        if len(payload) > 1048576:
            raise ValueError("本地推理输入超过 1 MB")
        request = Request(node.url + "/chat/completions", data=payload, headers=headers)
        with build_opener(NoRedirect(), ProxyHandler({})).open(request, timeout=timeout) as reply:
            raw = reply.read(2097153)
        if len(raw) > 2097152:
            raise ValueError("本地模型响应过长")
        data = json.loads(raw)
        output = data["choices"][0]["message"]["content"]
        if not isinstance(output, str) or not output.strip():
            raise ValueError("本地模型没有返回文本")
        stats = data.get("usage")
        tokens = stats.get("total_tokens") if isinstance(stats, dict) else None
        return output, tokens if type(tokens) is int and tokens >= 0 else None

    @staticmethod
    def _can_retry(exc):
        if isinstance(exc, HTTPError):
            return exc.code in (408, 425, 429, 500, 502, 503, 504)
        return isinstance(exc, (OSError, URLError, ValueError, KeyError, IndexError))

    def run(self, config, messages, max_tokens=None, temperature=None, *, prefer_local=False, node_id=None, private=False):
        generation = self.state.get(PREFS)
        baseline = generation.version if generation else 0
        policy = {**DEFAULT_POLICY, **(generation.value if generation else {})}
        config = dict(config)
        role = config.pop("_poji_role", "")
        prefer_local = prefer_local or (policy["mode"] == "hybrid" and policy["roles"].get(role) == "local")
        is_vision = any(isinstance(message.get("content"), list) for message in messages if isinstance(message, dict))
        legacy = policy["mode"] == "cloud" and baseline == 0 and not prefer_local and not private
        task = {
            "task_id": uuid4().hex, "trace_id": CURRENT_TRACE.get() or uuid4().hex,
            "capability": "vision" if is_vision else "chat", "schema_version": 1,
            "requested_model": str(config.get("model") or "")[:160], "mode": policy["mode"], "cancelled": False,
            "scope": "loopback" if private else "approved", "attempt": 0,
        }
        deadline = time.monotonic() + (180 if legacy else 24)
        with self._lock:
            if len(self._active) >= MAX_INFLIGHT:
                raise StateConflict("算力请求已满，请稍后再试")
            self._active[task["task_id"]] = task
        started = time.monotonic()

        def check():
            prefs = self.state.get(PREFS)
            if (prefs.version if prefs else 0) != baseline or task["cancelled"] or time.monotonic() >= deadline:
                raise PermissionDenied("请求已取消、到期或算力策略已变更")

        def dispatch(scope, provider, reason):
            check()
            with self._lock:
                task.update(attempt=task["attempt"] + 1, resolved_provider=scope, resolved_model=provider, reason=reason)

        local_first = policy["mode"] == "local" or prefer_local or private
        try:
            if private and policy["mode"] == "cloud":
                raise PermissionDenied("当前云端模式不允许局部私密任务")
            if prefer_local and policy["mode"] == "cloud" and node_id is None:
                raise PermissionDenied("请切换到混合或本地模式")
            try:
                requested = int(max_tokens or config.get("max_tokens") or 800)
            except (ValueError, TypeError):
                requested = 800
            budget = min(policy["budget"], max(1, requested))
            if not local_first:
                dispatch("cloud", config.get("model") or "deepseek-flash", "默认云端连接")
                try:
                    cloud_cfg = dict(config)
                    cloud_budget = max_tokens
                    if not legacy:
                        cloud_cfg.update(timeout=min(int(config.get("timeout") or 18), 18), _retries=0)
                        cloud_cfg.pop("_armor_budget", None)
                        cloud_budget = budget
                    output = self.cloud(cloud_cfg, messages, cloud_budget, temperature)
                    check()
                    task["status"] = "success"
                    return output
                except PermissionDenied:
                    raise
                except Exception:
                    if policy["mode"] != "hybrid" or not policy["fallback"] or is_vision:
                        raise
            local = [node for node in self.nodes() if (not is_vision or node.vision and node.scope == "loopback")
                     and (not private or node.scope == "loopback") and (node_id is None or node.id == node_id)]
            for node in local[:2]:
                dispatch(node.scope, node.model, "本地优先" if local_first else "已授权本地回退")
                task["node"] = node.id
                try:
                    output, usage = self._transport(node, messages, budget, temperature,
                                                    max(0.1, min(7, deadline - time.monotonic())))
                    check()
                except PermissionDenied:
                    raise
                except Exception as exc:
                    with self._lock:
                        self._samples[node.id] = {"ok": False, "at": time.time()}
                    if not self._can_retry(exc):
                        raise
                    continue
                with self._lock:
                    self._samples[node.id] = {"ok": True, "at": time.time()}
                task.update(status="success", usage_tokens=usage)
                return output
            raise RuntimeError("未找到可用的已授权本地算力。请登记服务或检查节点。")
        except Exception as exc:
            task.update(status="cancelled" if isinstance(exc, PermissionDenied) else "failed", error_type=type(exc).__name__)
            raise
        finally:
            with self._lock:
                task["duration_ms"] = int((time.monotonic() - started) * 1000)
                self._active.pop(task["task_id"], None)
                self._history.appendleft(dict(task))
            self.events.emit("compute.finished", "router", {"status": task.get("status", "failed"), "kind": task["capability"]},
                             trace_id=task["trace_id"])
