"""Session and story persistence service.

Keeps the existing on-disk shapes:
  data/sessions/<sid>.json   {id, character_id, title, created_at, updated_at, messages[]}
  data/stories/<cid>.md      Markdown blocks with ### timestamp / **speaker**
R02 hardening: session titles are now redacted on save as well as messages and
story text; existing files are not rewritten automatically.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import re
import secrets
import time
from pathlib import Path

from ..core.security import SecretRedactor
from ..core.storage import LocalStorageProvider, StorageProvider
from ..core.utils import now_iso, slugify


class SessionService:
    def __init__(self, storage: StorageProvider | None = None, redactor: SecretRedactor | None = None) -> None:
        self._storage = storage or LocalStorageProvider()
        self._redactor = redactor or SecretRedactor()

    @staticmethod
    def session_path(sid: str, session_dir: Path) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", sid or "")
        return Path(session_dir) / f"{safe}.json"

    def load(self, sid: str, session_dir: Path) -> dict | None:
        path = self.session_path(sid, session_dir)
        return self._storage.read_json(path, None) if self._storage.exists(path) else None

    def save(self, session: dict, session_dir: Path) -> None:
        sid = session.get("id") or f"s_{int(time.time())}_{secrets.token_hex(3)}"
        session["id"] = sid
        session["updated_at"] = now_iso()
        safe = copy.deepcopy(session)
        if "title" in safe:
            safe["title"] = self._redactor.redact(safe["title"])
        if "messages" in safe:
            safe["messages"] = self._redactor.redact(safe["messages"])
        self._storage.write_json(self.session_path(sid, session_dir), safe)

    def last(self, session_dir: Path) -> dict | None:
        files = self._storage.list_files(session_dir, "*.json")
        files = sorted(files, key=lambda p: self._storage.mtime(p), reverse=True)
        if not files:
            return None
        return self._storage.read_json(files[0], None)

    def list(self, session_dir: Path) -> list[dict]:
        files = sorted(self._storage.list_files(session_dir, "*.json"),
                       key=lambda p: self._storage.mtime(p), reverse=True)
        out = []
        for path in files:
            session = self._storage.read_json(path, {})
            out.append({
                "id": session.get("id", path.stem),
                "title": session.get("title", "未命名对话"),
                "character_id": session.get("character_id", ""),
                "updated_at": session.get("updated_at", ""),
                "count": len(session.get("messages", [])),
            })
        return out

    def append_story(self, character: dict, user_text: str, reply: str, story_dir: Path) -> None:
        path = Path(story_dir) / f"{character.get('id', 'character')}.md"
        stamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        safe_user = self._redactor.redact(str(user_text or ""))
        safe_reply = self._redactor.redact(str(reply or ""))
        block = f"\n### {stamp}\n**你**：{safe_user}\n\n**{character.get('name', '角色')}**：{safe_reply}\n"
        self._storage.append_text(path, block)

    def delete(self, sid: str, session_dir: Path) -> bool:
        return self._storage.delete(self.session_path(sid, session_dir))

    def clear_history(self, body: dict, session_dir: Path, story_dir: Path) -> dict:
        """Port of /api/history/clear; keeps the same response shape."""
        char_id = str(body.get("character_id") or "")
        clear_all = bool(body.get("all"))
        clear_story = bool(body.get("clear_story", True))
        sid = str(body.get("session_id") or "")
        removed = 0
        if clear_all:
            for session_file in self._storage.list_files(session_dir, "*.json"):
                try:
                    data = self._storage.read_json(session_file, {})
                    if not char_id or data.get("character_id") == char_id:
                        if self._storage.delete(session_file):
                            removed += 1
                except Exception:
                    continue
        elif sid:
            if self.delete(sid, session_dir):
                removed += 1
        if clear_story and char_id:
            self._storage.delete(Path(story_dir) / f"{slugify(char_id, 'character')}.md")
        return {"ok": True, "removed_sessions": removed, "story_cleared": clear_story}
