"""Durable, local reminder scheduling with an idempotent completion transition."""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import Future

from .events import Event, EventBus
from .state import StateConflict, StateEngine


LOG = logging.getLogger("poji.tasks")
PUBLIC_FIELDS = (
    "id", "character_id", "title", "mode", "due_at", "period", "status", "occurrence", "version",
    "ready_at", "completed_occurrence", "feedback_state", "feedback_text", "feedback_emotion",
)


class TaskNotFound(LookupError):
    pass


def _public(row) -> dict:
    return {name: row[name] for name in PUBLIC_FIELDS}


class TaskScheduler:
    def __init__(self, state: StateEngine, events: EventBus, feedback, *, clock=time.time, tick_interval=0.5):
        self.state = state
        self.events = events
        self._feedback = feedback
        self._clock = clock
        self._tick_interval = tick_interval
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self.on_completion = None
        with state.transaction(write=True) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS reminder_tasks (
                    id TEXT PRIMARY KEY, character_id TEXT NOT NULL, title TEXT NOT NULL, mode TEXT NOT NULL,
                    due_at INTEGER, initial_due INTEGER, period INTEGER, status TEXT NOT NULL, suspended_status TEXT,
                    occurrence INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
                    ready_at INTEGER, completed_occurrence INTEGER NOT NULL DEFAULT 0,
                    feedback_state TEXT NOT NULL DEFAULT 'none', feedback_text TEXT, feedback_emotion TEXT,
                    feedback_after REAL NOT NULL DEFAULT 0, feedback_attempts INTEGER NOT NULL DEFAULT 0,
                    trace_id TEXT NOT NULL, feedback_trace TEXT, updated_at REAL NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS reminder_due ON reminder_tasks(status, due_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS reminder_feedback ON reminder_tasks(feedback_state, feedback_after)")
            conn.execute("CREATE INDEX IF NOT EXISTS reminder_event ON reminder_tasks(status, character_id)")
        self._unsubscribe = events.subscribe_event("chat.generated", self._on_chat)

    def _event(self, name: str, row, trace: str | None = None) -> None:
        self.events.emit(name, "scheduler", {
            "task_id": row["id"], "character_id": row["character_id"], "status": row["status"],
            "occurrence": row["occurrence"], "version": row["version"],
        }, trace_id=trace or row["trace_id"], event_id=f"{row['id']}:{name}:{row['version']}")

    @staticmethod
    def _get(conn, task_id: str):
        row = conn.execute("SELECT * FROM reminder_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound("待办不存在")
        return row

    def create(self, body: dict, trace: str) -> dict:
        task_id = body["id"]
        character_id = body["character_id"]
        title = body["title"].strip()
        mode = body["mode"]
        due = body.get("due_at")
        period = body.get("period")
        workspace = body.get("workspace")
        now = self._clock()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", task_id) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", character_id):
            raise ValueError("待办或角色 ID 无效")
        if not 0 < len(title) <= 160 or mode not in {"once", "interval", "event"}:
            raise ValueError("待办标题或触发类型无效")
        if mode == "event":
            if due is not None or period is not None:
                raise ValueError("对话触发待办不需要时间参数")
        else:
            if due is None or not 0 < due <= 4102444800:
                raise ValueError("请选择有效的提醒时间")
            if mode == "interval" and (period is None or not 60 <= period <= 31536000):
                raise ValueError("重复间隔须为 1 分钟至 365 天")
            if mode == "once" and period is not None:
                raise ValueError("一次性待办不需要重复间隔")
        with self.state.transaction(write=True) as conn:
            if workspace is not None:
                if conn.execute("SELECT 1 FROM workspaces WHERE id=? AND deleted=0", (workspace,)).fetchone() is None:
                    raise TaskNotFound("工作台不存在")
            old = conn.execute("SELECT * FROM reminder_tasks WHERE id=?", (task_id,)).fetchone()
            if old is not None:
                if workspace is not None and conn.execute(
                    "SELECT 1 FROM workspace_tasks WHERE id=? AND workspace=?", (task_id, workspace),
                ).fetchone() is None:
                    raise StateConflict("任务编号已使用")
                if (old["title"], old["character_id"], old["mode"], old["initial_due"], old["period"]) != (
                    title, character_id, mode, due, period,
                ):
                    raise StateConflict("此待办 ID 已使用")
                return _public(old)
            active = conn.execute("SELECT count(*) FROM reminder_tasks WHERE status NOT IN ('completed','cancelled')").fetchone()[0]
            if active >= 256:
                raise StateConflict("已达到 256 条活动待办上限")
            status = "waiting" if mode == "event" else "scheduled"
            conn.execute("""
                INSERT INTO reminder_tasks (id, character_id, title, mode, due_at, initial_due, period, status, trace_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (task_id, character_id, title, mode, due, due, period, status, trace, now))
            if workspace is not None:
                conn.execute("INSERT INTO workspace_tasks VALUES (?,?)", (task_id, workspace))
            row = self._get(conn, task_id)
        self._event("task.created", row)
        return _public(row)

    def list(self, workspace=None) -> list[dict]:
        with self.state.transaction() as conn:
            if workspace is None:
                rows = conn.execute("""
                    SELECT * FROM reminder_tasks ORDER BY status IN ('completed','cancelled'), updated_at DESC LIMIT 350
                """).fetchall()
            else:
                rows = conn.execute("""
                    SELECT t.* FROM reminder_tasks t JOIN workspace_tasks w ON t.id=w.id WHERE w.workspace=?
                    ORDER BY status IN ('completed','cancelled'), updated_at DESC LIMIT 350
                """, (workspace,)).fetchall()
        return [_public(row) for row in rows]

    def ready_count(self, character_id: str) -> int:
        with self.state.transaction() as conn:
            return conn.execute(
                "SELECT count(*) FROM reminder_tasks WHERE status='ready' AND character_id=?", (character_id,),
            ).fetchone()[0]

    def change(self, body: dict, trace: str) -> dict:
        task_id, occurrence, action = body["id"], body["occurrence"], body["action"]
        if action not in {"complete", "pause", "resume", "cancel"} or occurrence < 1:
            raise ValueError("无效的待办操作")
        now = self._clock()
        with self.state.transaction(write=True) as conn:
            row = self._get(conn, task_id)
            status = row["status"]
            if action == "complete" and row["completed_occurrence"] >= occurrence:
                return _public(row)
            if row["occurrence"] != occurrence:
                raise StateConflict("待办周期已更新，请刷新")
            if (action, status) in {("pause", "paused"), ("cancel", "cancelled")}:
                return _public(row)
            if action == "resume" and status in {"ready", "waiting", "scheduled"}:
                return _public(row)
            if status in {"completed", "cancelled"} or (action == "complete" and status == "paused"):
                raise StateConflict("当前状态不能执行此操作")
            if action == "complete":
                self._complete(conn, row, now, trace)
                if self.on_completion is not None:
                    self.on_completion(conn, row, trace)
            else:
                new_status = {"pause": "paused", "resume": row["suspended_status"], "cancel": "cancelled"}[action]
                conn.execute("""
                    UPDATE reminder_tasks SET status=?, suspended_status=?, version=version+1, updated_at=?
                    WHERE id=?
                """, (new_status, status if action == "pause" else None, now, task_id))
            updated = self._get(conn, task_id)
        event = {"complete": "task.completed", "pause": "task.paused", "resume": "task.resumed", "cancel": "task.cancelled"}[action]
        self._event(event, updated, trace)
        return _public(updated)

    @staticmethod
    def _complete(conn, row, now: float, trace: str) -> None:
        occurrence = row["occurrence"]
        due = row["due_at"]
        if row["mode"] == "interval":
            period = row["period"]
            due += period * max(1, (int(now) - due) // period + 1)
            status = "scheduled"
            following = occurrence + 1
        else:
            status = "completed"
            following = occurrence
        conn.execute("""
            UPDATE reminder_tasks SET status=?, due_at=?, occurrence=?, version=version+1, ready_at=NULL,
                completed_occurrence=?, feedback_state='pending', feedback_text=NULL, feedback_emotion=NULL,
                feedback_after=?, feedback_attempts=0, feedback_trace=?, updated_at=? WHERE id=?
        """, (status, due, following, occurrence, now, trace, now, row["id"]))

    def _ready(self, conn, rows, now: float) -> list:
        updated = []
        for row in rows:
            conn.execute("""
                UPDATE reminder_tasks SET status='ready', ready_at=?, version=version+1, updated_at=? WHERE id=?
            """, (int(now), now, row["id"]))
            updated.append(self._get(conn, row["id"]))
        return updated

    def _on_chat(self, event: Event) -> None:
        character = event.payload.get("character_id")
        now = self._clock()
        with self.state.transaction(write=True) as conn:
            rows = conn.execute(
                "SELECT * FROM reminder_tasks WHERE status='waiting' AND character_id=?", (character,),
            ).fetchall()
            updated = self._ready(conn, rows, now)
        for row in updated:
            self._event("task.reminder_ready", row, event.trace_id)

    def tick(self) -> None:
        now = self._clock()
        with self.state.transaction(write=True) as conn:
            due = conn.execute(
                "SELECT * FROM reminder_tasks WHERE status='scheduled' AND due_at<=? ORDER BY due_at LIMIT 50", (now,),
            ).fetchall()
            updated = self._ready(conn, due, now)
            rows = conn.execute("""
                SELECT * FROM reminder_tasks WHERE feedback_state='pending' AND feedback_after<=?
                ORDER BY feedback_after LIMIT 4
            """, (now,)).fetchall()
            for row in rows:
                # This short lease expires after a crash. Feedback is a pure formatter so a retry is safe.
                conn.execute("""
                    UPDATE reminder_tasks SET feedback_attempts=feedback_attempts+1, feedback_after=? WHERE id=?
                """, (now + 6, row["id"]))
        for row in updated:
            self._event("task.reminder_ready", row)
        for row in rows:
            self._send_feedback(row)

    def _send_feedback(self, row) -> None:
        attempt = row["feedback_attempts"] + 1

        def receive(future: Future) -> None:
            try:
                result = future.result()
            except Exception:
                result = None
            try:
                self._save_feedback(row, attempt, result)
            except Exception as exc:
                LOG.warning("feedback update failed: %s", type(exc).__name__)

        if attempt > 2:
            self._save_feedback(row, attempt, None)
            return
        try:
            future = self._feedback(row["character_id"], row["completed_occurrence"], row["feedback_trace"])
        except Exception:
            self._save_feedback(row, attempt, None)
        else:
            future.add_done_callback(receive)

    def _save_feedback(self, row, attempt: int, feedback: dict | None) -> None:
        now = self._clock()
        text = feedback["text"] if feedback else None
        emotion = feedback["emotion"] if feedback else None
        status = "ready" if feedback else ("pending" if attempt < 2 else "fallback")
        if status == "fallback":
            text, emotion = "已完成这项待办。", "平静"
        with self.state.transaction(write=True) as conn:
            changed = conn.execute("""
                UPDATE reminder_tasks SET feedback_state=?, feedback_text=?, feedback_emotion=?,
                    feedback_after=?, version=version+1, updated_at=?
                WHERE id=? AND completed_occurrence=? AND feedback_attempts=? AND feedback_state='pending'
            """, (status, text, emotion, now + 1.0, now, row["id"], row["completed_occurrence"], attempt)).rowcount
            updated = self._get(conn, row["id"]) if changed else None
        if updated is not None and status in {"ready", "fallback"}:
            self._event("task.feedback_ready", updated, row["feedback_trace"])

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="poji-task-scheduler", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._halt.is_set():
            try:
                self.tick()
            except Exception as exc:
                LOG.warning("task scheduler tick failed: %s", type(exc).__name__)
            self._halt.wait(self._tick_interval)

    def close(self) -> None:
        self._halt.set()
        self._unsubscribe()
        if self._thread is not None:
            self._thread.join(4)
