"""Declarative project workspaces. Bookkeeping lives apart from layout history."""
from __future__ import annotations

import json
import re
from uuid import uuid4

from .capabilities import Caller, Capability, Schema
from .state import StateConflict

TYPES = {
    "text": "", "stage": "roles", "tasks": "tasks", "calendar": "tasks",
    "timer": "clock", "progress": "tasks", "table": "tasks", "knowledge": "notes",
    "files": "references", "devices": "devices", "button": "", "input": "",
}
ACTIONS = {"task.create", "task.change", "note.add", "reference.add"}
USER = Caller("workspace-user", frozenset({"task.manage", "workspace.edit"}))
ID = re.compile(r"[a-zA-Z0-9_-]{1,90}")


def validate_schema(value):
    if not isinstance(value, dict) or set(value) != {
        "workspace_id", "title", "layout", "components", "data_bindings", "action_refs", "schema_version", "theme",
    }:
        raise ValueError("工作台字段不匹配")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not isinstance(value["workspace_id"], str) or not ID.fullmatch(value["workspace_id"])):
        raise ValueError("工作台版本或编号无效")
    if value["layout"] not in ("columns", "stack") or value["theme"] not in ("aero", "ink", "sand"):
        raise ValueError("未知布局或主题")
    if not isinstance(value["title"], str) or not 0 < len(value["title"].strip()) <= 100:
        raise ValueError("工作台标题无效")
    bindings, actions, items = value["data_bindings"], value["action_refs"], value["components"]
    if not isinstance(bindings, dict) or any(key != item or item not in TYPES.values() or not item for key, item in bindings.items()):
        raise ValueError("未知数据绑定")
    if not isinstance(actions, list) or any(not isinstance(item, str) or item not in ACTIONS for item in actions):
        raise ValueError("未知动作引用")
    if not isinstance(items, list) or not 1 <= len(items) <= 16:
        raise ValueError("工作台须包含 1 至 16 个组件")
    for item in items:
        if not isinstance(item, dict) or set(item) - {"type", "title", "text", "bind", "action"}:
            raise ValueError("组件属性无效")
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError("未知工作台组件")
        if any(not isinstance(v, str) or len(v) > 500 for v in item.values()):
            raise ValueError("组件属性须为短文本")
        if item.get("bind", "") != TYPES[kind] or (TYPES[kind] and TYPES[kind] not in bindings):
            raise ValueError("组件数据源不匹配")
        allowed = {"button": {"task.create"}, "input": {"note.add", "reference.add"}, "tasks": {"task.change"}}
        if "action" in item and (item["action"] not in actions or item["action"] not in allowed.get(kind, set())):
            raise ValueError("组件动作未获准")
        if kind in {"button", "input"} and "action" not in item:
            raise ValueError("交互组件缺少动作")
    return value


def template(title="开发项目", workspace_id=None):
    return {
        "workspace_id": workspace_id or uuid4().hex, "title": title, "layout": "columns",
        "theme": "aero", "schema_version": 1,
        "data_bindings": {key: key for key in ("tasks", "clock", "notes", "roles", "references")},
        "action_refs": sorted(ACTIONS),
        "components": [
            {"type": "stage", "title": "角色", "bind": "roles"},
            {"type": "tasks", "title": "项目待办", "bind": "tasks", "action": "task.change"},
            {"type": "progress", "title": "完成进度", "bind": "tasks"},
            {"type": "calendar", "title": "到期安排", "bind": "tasks"},
            {"type": "knowledge", "title": "项目记录", "bind": "notes"},
            {"type": "input", "title": "添加备注", "action": "note.add"},
            {"type": "button", "title": "新建待办", "action": "task.create"},
        ],
    }


def decode_model(text):
    if not isinstance(text, str) or len(text) > 16000:
        raise ValueError("模型提案格式无效")
    try:
        raw = text.strip()
        if raw.startswith("```") and raw.endswith("```"):
            raw = raw.split("\n", 1)[1][:-3].strip()
        return json.loads(raw)
    except (ValueError, IndexError, RecursionError) as exc:
        raise ValueError("模型没有返回有效的 JSON 提案") from exc


class WorkspaceService:
    def __init__(self, core, characters):
        self.core = core
        self.state = core.state
        self.characters = characters
        self.device_snapshot = None
        with self.state.transaction(write=True) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS workspaces (
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_versions (
                id TEXT NOT NULL, revision INTEGER NOT NULL, schema TEXT NOT NULL, PRIMARY KEY(id, revision))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_tasks (
                id TEXT PRIMARY KEY, workspace TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS workspace_notes (
                id TEXT PRIMARY KEY, workspace TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL)""")
        for name in ("note.add", "reference.add"):
            core.gateway.register(Capability(
                "workspace." + name, "workspace", 1, "workspace.edit",
                Schema({"workspace": str, "id": str, "text": str}), Schema({"id": str}), "local_state", 3,
                (lambda payload, _trace, _limit, kind=name: self.add_note(payload, kind)),
            ))

    def list(self):
        with self.state.transaction() as conn:
            rows = conn.execute("""SELECT w.revision, v.schema FROM workspaces w JOIN workspace_versions v
                ON w.id=v.id AND w.revision=v.revision WHERE deleted=0 ORDER BY w.rowid DESC LIMIT 100""").fetchall()
        return [{"revision": row["revision"], "schema": json.loads(row["schema"])} for row in rows]

    @staticmethod
    def _row(conn, key):
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("工作台编号无效")
        row = conn.execute("SELECT * FROM workspaces WHERE id=?", (key,)).fetchone()
        if row is None or row["deleted"]:
            raise LookupError("工作台不存在")
        return row

    def save(self, schema, expected=0):
        validate_schema(schema)
        if type(expected) is not int or expected < 0:
            raise ValueError("版本无效")
        key = schema["workspace_id"]
        with self.state.transaction(write=True) as conn:
            row = conn.execute("SELECT * FROM workspaces WHERE id=?", (key,)).fetchone()
            if (row["revision"] if row else 0) != expected or (row and row["deleted"]):
                raise StateConflict("工作台已变更，请刷新")
            if row is None:
                if conn.execute("SELECT count(*) FROM workspaces WHERE deleted=0").fetchone()[0] >= 100:
                    raise ValueError("工作台数量已达上限")
                conn.execute("INSERT INTO workspaces(id, revision) VALUES(?, 1)", (key,))
            else:
                conn.execute("UPDATE workspaces SET revision=? WHERE id=?", (expected + 1, key))
            conn.execute("INSERT INTO workspace_versions VALUES(?,?,?)",
                         (key, expected + 1, json.dumps(schema, ensure_ascii=False)))
        return {"schema": schema, "revision": expected + 1}

    def history(self, key):
        with self.state.transaction() as conn:
            self._row(conn, key)
            rows = conn.execute("SELECT * FROM workspace_versions WHERE id=? ORDER BY revision DESC LIMIT 100", (key,))
            return [{"revision": row["revision"], "schema": json.loads(row["schema"])} for row in rows]

    def delete(self, key, revision):
        with self.state.transaction(write=True) as conn:
            if self._row(conn, key)["revision"] != revision:
                raise StateConflict("工作台已变更，请刷新")
            conn.execute("UPDATE workspaces SET deleted=1 WHERE id=?", (key,))

    def snapshot(self, key):
        with self.state.transaction() as conn:
            self._row(conn, key)
            notes = [dict(row) for row in conn.execute(
                "SELECT id, kind, text FROM workspace_notes WHERE workspace=? ORDER BY rowid DESC LIMIT 50", (key,))]
        return {"tasks": self.core.tasks.list(key),
                "notes": [item for item in notes if item["kind"] == "note.add"],
                "references": [item for item in notes if item["kind"] == "reference.add"],
                "roles": [{"id": row["id"], "name": row["name"]} for row in self.characters()],
                "devices": self.device_snapshot() if self.device_snapshot else []}

    def add_note(self, body, kind):
        text = body["text"].strip()
        if not 0 < len(text) <= 600 or not ID.fullmatch(body["id"]):
            raise ValueError("记录格式无效")
        with self.state.transaction(write=True) as conn:
            self._row(conn, body["workspace"])
            conn.execute("INSERT OR IGNORE INTO workspace_notes VALUES (?, ?, ?, ?)",
                         (body["id"], body["workspace"], kind, text))
            existing = conn.execute("SELECT workspace, kind, text FROM workspace_notes WHERE id=?", (body["id"],)).fetchone()
            if tuple(existing) != (body["workspace"], kind, text):
                raise StateConflict("记录编号已使用")
        return {"id": body["id"]}

    def action(self, key, name, payload):
        if name not in ACTIONS or not isinstance(payload, dict):
            raise ValueError("动作无效")
        with self.state.transaction() as conn:
            row = self._row(conn, key)
            schema = json.loads(conn.execute(
                "SELECT schema FROM workspace_versions WHERE id=? AND revision=?", (key, row["revision"])).fetchone()[0])
            if name not in schema["action_refs"] or not any(c.get("action") == name for c in schema["components"]):
                raise ValueError("工作台未声明该动作")
        if name not in {"task.create", "task.change"}:
            return self.core.gateway.invoke("workspace." + name, {**payload, "workspace": key}, USER).result()
        task_id = payload.get("id")
        if not isinstance(task_id, str):
            raise ValueError("任务编号无效")
        # The scheduler writes the workspace link within the same creation transaction.
        if name == "task.create":
            return self.core.gateway.invoke("task.create", {**payload, "workspace": key}, USER).result()
        with self.state.transaction() as conn:
            if conn.execute("SELECT 1 FROM workspace_tasks WHERE id=? AND workspace=?", (task_id, key)).fetchone() is None:
                raise LookupError("该任务不属于此工作台")
        return self.core.gateway.invoke(name, payload, USER).result()
