"""User-approved, bounded workflow for project completion events."""
from __future__ import annotations

import json
from uuid import uuid4

from .permissions import PermissionDenied
from .state import StateConflict
from .workspaces import decode_model

EXAMPLE = {"schema_version": 1, "trigger": "task.completed", "steps": ["record", "story"]}
PACK_TYPE = "poji-workflow"


def validate_workflow(value):
    if (not isinstance(value, dict) or set(value) != set(EXAMPLE)
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["trigger"] != "task.completed" or not isinstance(value["steps"], list)
            or not value["steps"] or len(value["steps"]) > 2
            or any(not isinstance(step, str) or step not in ("record", "story") for step in value["steps"])
            or len(set(value["steps"])) != len(value["steps"])):
        raise ValueError("工作流仅接受待办完成事件和记录、剧情积木")
    return value


class WorkflowService:
    def __init__(self, core, workspaces, settings, model, load_character):
        self.core = core
        self.workspaces = workspaces
        self.state = core.state
        self.settings = settings
        self.model = model
        self.load_character = load_character
        with self.state.transaction(write=True) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS project_workflows (
                workspace TEXT PRIMARY KEY, schema TEXT NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS project_facts (
                workspace TEXT NOT NULL, id TEXT NOT NULL, source TEXT NOT NULL, content TEXT NOT NULL,
                trace TEXT NOT NULL, PRIMARY KEY(workspace,id))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS project_story (
                workspace TEXT PRIMARY KEY, milestones INTEGER NOT NULL)""")
        core.tasks.on_completion = self.completed

    def completed(self, conn, task, trace):
        linked = conn.execute(
            """SELECT f.workspace,f.schema FROM project_workflows f JOIN workspace_tasks t ON f.workspace=t.workspace
               JOIN workspaces w ON w.id=f.workspace WHERE f.enabled=1 AND w.deleted=0 AND t.id=?""",
            (task["id"],),
        ).fetchone()
        if linked is None:
            return
        key = linked["workspace"]
        for step in json.loads(linked["schema"])["steps"]:
            if step == "record":
                conn.execute("INSERT OR IGNORE INTO project_facts VALUES (?,?,?,?,?)",
                             (key, f"{task['id']}:{task['occurrence']}", "task.completed", task["title"], trace))
            elif step == "story":
                conn.execute("""INSERT INTO project_story VALUES (?,1)
                    ON CONFLICT(workspace) DO UPDATE SET milestones=milestones+1""", (key,))

    def _propose(self, body):
        if body.get("authorize_model") is not True:
            raise PermissionDenied("请确认将本次需求交给已配置模型")
        request = body["request"]
        if not isinstance(request, str) or not 0 < len(request.strip()) <= 1200:
            raise ValueError("需求须为 1 至 1200 字")
        return request

    def _model(self, system, request, tokens):
        config = dict(self.settings()["models"]["chat"])
        config.update(timeout=15, _retries=0)
        return self.model(config, [{"role": "system", "content": system},
                                   {"role": "user", "content": request}], tokens, 0.15)

    def operate(self, body):
        if body is None:
            return {"capabilities": ["workspace.preview", "task.completed", "workflow.record", "workflow.story"]}
        op, key = body.get("op"), body.get("id")
        if op == "template":
            return {"schema": EXAMPLE}
        if op == "propose":
            schema = decode_model(self._model(
                "输出 JSON 工作流，只能从示例的两个 steps 中选择。示例：" + json.dumps(EXAMPLE),
                self._propose(body), 300,
            ))
            return {"schema": validate_workflow(schema)}
        if op == "preview":
            return {"schema": validate_workflow(body["schema"])}
        if op == "import":
            pack = body["pack"]
            if not isinstance(pack, dict) or set(pack) != {"type", "version", "workflow", "dependencies", "permissions"}:
                raise ValueError("创作者包结构无效")
            if (pack["type"] != PACK_TYPE or type(pack["version"]) is not int or pack["version"] != 1
                    or pack["dependencies"] != ["core.workspace"] or pack["permissions"] != ["project.local"]):
                raise ValueError("创作者包版本、依赖或权限无效")
            return {"schema": validate_workflow(pack["workflow"])}
        if op == "collaborate":
            request = self._propose(body)
            roles = body["roles"]
            if not isinstance(roles, list) or not 1 <= len(roles) <= 2 or any(not isinstance(role, str) for role in roles):
                raise ValueError("请选择一至两个角色")
            if len(set(roles)) != len(roles):
                raise ValueError("角色不可重复")
            with self.state.transaction() as conn:
                self.workspaces._row(conn, key)
            result = []
            for index, role in enumerate(roles):
                spec = self.load_character(role)
                if not spec or spec.get("id") != role:
                    raise LookupError("角色不存在")
                duty = "梳理步骤" if index == 0 else "检查风险和缺漏"
                suggestion = self._model(f"角色 {spec.get('name', '角色')}，职责：{duty}。仅提供项目建议，限 150 字。", request, 400)
                result.append({"role": role, "duty": duty, "text": str(suggestion)[:600]})
            trace = uuid4().hex
            self.core.events.emit("workspace.collaboration", "planner", {"workspace": key, "roles": roles}, trace_id=trace)
            return {"suggestions": result, "trace_id": trace}
        if op in {"save", "toggle", "memory"} and body.get("confirmed") is not True:
            raise PermissionDenied("请确认此操作")
        with self.state.transaction(write=op in {"save", "toggle", "memory"}) as conn:
            self.workspaces._row(conn, key)
            row = conn.execute("SELECT * FROM project_workflows WHERE workspace=?", (key,)).fetchone()
            if op == "status":
                facts = [dict(item) for item in conn.execute("""SELECT * FROM project_facts WHERE workspace=?
                    ORDER BY rowid DESC LIMIT 50""", (key,))]
                story = conn.execute("SELECT milestones FROM project_story WHERE workspace=?", (key,)).fetchone()
                return {"workflow": dict(row) if row else None, "facts": facts, "milestones": story[0] if story else 0}
            if op == "export" and row:
                return {"pack": {"type": PACK_TYPE, "version": 1, "workflow": json.loads(row["schema"]),
                                 "dependencies": ["core.workspace"], "permissions": ["project.local"]}}
            if op in {"save", "toggle"}:
                if body.get("revision", 0) != (row["revision"] if row else 0):
                    raise StateConflict("工作流已变化，请刷新")
                if op == "toggle" and (row is None or type(body.get("enabled")) is not bool):
                    raise ValueError("工作流状态无效")
                schema = validate_workflow(body["schema"]) if op == "save" else json.loads(row["schema"])
                enabled = op == "toggle" and body["enabled"]
                revision = (row["revision"] if row else 0) + 1
                conn.execute("""INSERT INTO project_workflows VALUES (?,?,?,?) ON CONFLICT(workspace)
                    DO UPDATE SET schema=excluded.schema, enabled=excluded.enabled, revision=excluded.revision""",
                    (key, json.dumps(schema), int(enabled), revision))
                return {"revision": revision, "enabled": enabled}
            if op == "memory":
                fact = body["fact"]
                if body.get("delete") is True:
                    conn.execute("DELETE FROM project_facts WHERE workspace=? AND id=?", (key, fact))
                else:
                    text = body["text"]
                    if not isinstance(text, str) or not 0 < len(text.strip()) <= 600:
                        raise ValueError("记忆内容无效")
                    conn.execute("UPDATE project_facts SET content=?,source='user.correction' WHERE workspace=? AND id=?", (text, key, fact))
                return {}
        raise ValueError("未知工作流操作")
