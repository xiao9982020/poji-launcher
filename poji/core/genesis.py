"""Same-origin system endpoints for Genesis workspaces."""
from __future__ import annotations

import json
import logging
from uuid import uuid4

from .permissions import PermissionDenied
from .devices import DeviceBridge
from .compute import ComputeRouter
from .edge_sim import EdgeSimulator
from .state import StateConflict
from .workspaces import WorkspaceService, decode_model, template, validate_schema
from .workflows import WorkflowService

LOG = logging.getLogger("poji.genesis")


class GenesisService:
    def __init__(self, core, characters, load_character, settings, model, root):
        self.core = core
        self.workspaces = WorkspaceService(core, characters)
        self.characters = characters
        self.load_character = load_character
        self.settings = settings
        self.compute = ComputeRouter(core.state, settings, core.events, model)
        self.model = self.compute.run
        self.workflows = WorkflowService(core, self.workspaces, settings, self.model, load_character)
        self.devices = DeviceBridge(core, root)
        self.workspaces.device_snapshot = self.devices.workspace_snapshot
        self.edge = EdgeSimulator(core.state)

    def handle(self, area, body, *, write=False):
        try:
            if write and not isinstance(body, dict):
                raise ValueError("请求须为对象")
            operation = {"workspaces": self._workspace, "workflows": self.workflows.operate,
                         "devices": self.devices.operate, "compute": self._compute,
                         "edge-simulator": lambda payload: self.edge.view() if payload is None else self.edge.update(payload)}.get(area)
            if operation is None:
                raise LookupError("未知 Genesis 入口")
            return 200, {"ok": True, **operation(body if write else None)}
        except PermissionDenied as exc:
            return 403, {"ok": False, "error": str(exc)}
        except KeyError:
            return 400, {"ok": False, "error": "请求缺少必填字段"}
        except LookupError as exc:
            return 404, {"ok": False, "error": str(exc)}
        except StateConflict as exc:
            return 409, {"ok": False, "error": str(exc)}
        except (ValueError, TypeError, RecursionError) as exc:
            return 400, {"ok": False, "error": str(exc)}
        except Exception as exc:
            LOG.warning("Genesis %s: %s", area, type(exc).__name__)
            return 502, {"ok": False, "error": "服务暂不可用，请查看配置后重试"}

    def _compute(self, body):
        roles = [{"id": role["id"], "name": role["name"]} for role in self.characters()]
        if body and body.get("op") == "role-route" and not any(role["id"] == body.get("role") for role in roles):
            raise LookupError("角色不存在")
        return {**self.compute.operate(body), "roles": roles}

    def _workspace(self, body):
        store = self.workspaces
        if body is None:
            return {"workspaces": store.list()}
        action, key = body.get("op"), body.get("id")
        if action == "template":
            return {"schema": template()}
        if action == "propose":
            if body.get("authorize_model") is not True:
                raise PermissionDenied("请确认将本次需求交给已配置模型")
            request = body["request"]
            if not isinstance(request, str) or not 0 < len(request.strip()) <= 1200:
                raise ValueError("项目需求须为 1 至 1200 字")
            sample = template()
            config = dict(self.settings()["models"]["chat"])
            config.update(timeout=18, _retries=0)
            text = self.model(config, [
                {"role": "system", "content": "输出一个 JSON 工作台对象。只使用示例组件、数据和动作，可改标题和组件顺序。示例：" + json.dumps(sample, ensure_ascii=False)},
                {"role": "user", "content": request},
            ], 1300, 0.1)
            proposal = decode_model(text)
            if not isinstance(proposal, dict):
                raise ValueError("提案须为工作台对象")
            proposal["workspace_id"] = uuid4().hex
            return {"schema": validate_schema(proposal)}
        if action == "preview":
            return {"schema": validate_schema(body["schema"])}
        if action == "save":
            if body.get("confirmed") is not True:
                raise PermissionDenied("请先预览并确认保存")
            return store.save(body["schema"], body.get("revision", 0))
        if action == "data":
            return store.snapshot(key)
        if action == "history":
            return {"versions": store.history(key)}
        if action == "copy":
            if body.get("confirmed") is not True:
                raise PermissionDenied("请确认复制工作台")
            latest = store.history(key)[0]["schema"]
            return store.save({**latest, "workspace_id": uuid4().hex, "title": (latest["title"][:96] + " 副本")})
        if action == "delete":
            if body.get("confirmed") is not True:
                raise PermissionDenied("请确认删除工作台")
            store.delete(key, body["revision"])
            return {}
        if action == "action":
            return {"result": store.action(key, body["action"], body["payload"])}
        raise ValueError("未知的工作台操作")
