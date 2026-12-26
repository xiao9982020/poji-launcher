"""Request handlers for stable core CRUD/settings/session routes.

The HTTP Handler in app.py keeps the literal route branches (R01 baseline
contract) but delegates the request handling below to this module. Dependencies
are injected callables; this module never imports app and never touches files
directly.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class ApiDependencies:
    load_settings: Callable[[], dict]
    public_settings: Callable[[dict], dict]
    save_settings_from_client: Callable[[dict], dict]
    reset_settings: Callable[[], dict]
    list_characters: Callable[[], list]
    load_character: Callable[[str], dict | None]
    save_character: Callable[[dict], dict]
    delete_character: Callable[[str], dict]
    initialize_backgrounds: Callable[[str], dict | None]
    list_sessions: Callable[[], list]
    last_session: Callable[[], dict | None]
    load_session: Callable[[str], dict | None]
    read_story: Callable[[str], str]
    clear_history: Callable[[dict], dict]
    export_character: Callable[[str], dict | None]
    import_character: Callable[[dict], dict]
    desktop_input_available: Callable[[], bool]
    portable_runtime: bool = False
    ocr_ready: Callable[[], bool] | None = None


class ApiRoutes:
    def __init__(self, deps: ApiDependencies) -> None:
        self.deps = deps

    # --- GET ---------------------------------------------------------------
    def health(self) -> tuple[int, dict]:
        ocr_ready = False
        if self.deps.ocr_ready is not None:
            try:
                ocr_ready = bool(self.deps.ocr_ready())
            except Exception:
                ocr_ready = False
        else:
            try:
                import rapidocr_onnxruntime  # noqa: F401
                ocr_ready = True
            except Exception:
                ocr_ready = False
        return 200, {
            "ok": True,
            "desktop_input": bool(self.deps.desktop_input_available()),
            "ocr": ocr_ready,
            "portable_runtime": bool(self.deps.portable_runtime),
        }

    def state(self) -> tuple[int, dict]:
        settings = self.deps.load_settings()
        last = self.deps.last_session() if settings.get("behavior", {}).get("resume_last") else None
        return 200, {
            "ok": True,
            "settings": self.deps.public_settings(settings),
            "characters": self.deps.list_characters(),
            "last_session": last,
        }

    def settings_get(self) -> tuple[int, dict]:
        return 200, {"ok": True, "settings": self.deps.public_settings(self.deps.load_settings())}

    def status(self) -> tuple[int, dict]:
        settings = self.deps.load_settings()
        chat = settings.get("models", {}).get("chat", {})
        vision = settings.get("models", {}).get("vision", {})
        return 200, {
            "ok": True,
            "chat_model": chat.get("model"),
            "vision_model": vision.get("model"),
            "mode": "real" if chat.get("api_key") else "offline",
        }

    def characters_list(self) -> tuple[int, dict]:
        return 200, {"ok": True, "characters": self.deps.list_characters()}

    def character_get(self, cid: str) -> tuple[int, dict]:
        char = self.deps.load_character(cid.strip("/"))
        if not char:
            return 404, {"ok": False, "error": "角色不存在"}
        return 200, {"ok": True, "character": char}

    def character_export(self, cid: str) -> tuple[int, dict]:
        char = self.deps.load_character(cid.strip("/"))
        if not char:
            return 404, {"ok": False, "error": "角色不存在"}
        bundle = self.deps.export_character(cid.strip("/"))
        if not bundle:
            return 404, {"ok": False, "error": "角色不存在"}
        return 200, {"ok": True, "bundle": bundle}

    def sessions_list(self) -> tuple[int, dict]:
        return 200, {"ok": True, "sessions": self.deps.list_sessions()}

    def session_last(self) -> tuple[int, dict]:
        return 200, {"ok": True, "session": self.deps.last_session()}

    def session_get(self, sid: str) -> tuple[int, dict]:
        session = self.deps.load_session(sid.strip("/"))
        return 200 if session else 404, {"ok": bool(session), "session": session}

    def story_get(self, character_id: str) -> tuple[int, dict]:
        return 200, {"ok": True, "story": self.deps.read_story(character_id)}

    # --- POST / DELETE -----------------------------------------------------
    def settings_save(self, body: dict) -> tuple[int, dict]:
        settings = self.deps.save_settings_from_client(body if isinstance(body, dict) else {})
        return 200, {"ok": True, "settings": self.deps.public_settings(settings)}

    def settings_reset(self) -> tuple[int, dict]:
        fresh = self.deps.reset_settings()
        return 200, {"ok": True, "settings": self.deps.public_settings(fresh)}

    def character_save(self, cid: str, body: dict) -> tuple[int, dict]:
        char = dict(body or {})
        char["id"] = cid
        saved = self.deps.save_character(char)
        return 200, {"ok": True, "character": saved}

    def character_delete(self, cid: str) -> tuple[int, dict]:
        if not cid or "/" in cid or "\\" in cid:
            return 400, {"ok": False, "error": "无效的角色 ID"}
        try:
            return 200, self.deps.delete_character(cid)
        except FileNotFoundError:
            return 404, {"ok": False, "error": "角色不存在"}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}

    def backgrounds_init(self, cid: str) -> tuple[int, dict]:
        char = self.deps.initialize_backgrounds(cid)
        if not char:
            return 404, {"ok": False, "error": "角色不存在"}
        return 200, {"ok": True, "character": char}

    def character_import(self, bundle: dict) -> tuple[int, dict]:
        try:
            char = self.deps.import_character(bundle)
        except RecursionError:
            return 400, {"ok": False, "error": "角色文件嵌套过深"}
        except ValueError as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 200, {"ok": True, "character": char}

    def history_clear(self, body: dict) -> tuple[int, dict]:
        return 200, self.deps.clear_history(body if isinstance(body, dict) else {})

    @staticmethod
    def dumps(payload: dict) -> bytes:
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")
