"""Character normalization, persistence and pack import/export.

Data format is unchanged. R02 hardening: advanced.state/variables are redacted
before saving and exporting; existing files are not rewritten automatically.
"""
from __future__ import annotations

import base64
import copy
import json
import mimetypes
import re
import secrets
import shutil
import threading
from pathlib import Path

from ..core.config import DEFAULT_BACKGROUND_LIBRARY, DEFAULT_BACKGROUND_TAGS
from ..core.security import SecretRedactor
from ..core.storage import LocalStorageProvider, StorageProvider
from ..core.utils import now_iso, safe_static_path, slugify
from .advanced import normalize_advanced


def derive_background_tags(bg: dict) -> list[str]:
    if not isinstance(bg, dict):
        return []
    tags = []
    for raw in (bg.get("tags") or []):
        text = str(raw or "").strip()
        if text and text not in tags:
            tags.append(text[:20])
    bg_id = str(bg.get("id") or "")
    for tag in DEFAULT_BACKGROUND_TAGS.get(bg_id, []):
        if tag not in tags:
            tags.append(tag)
    name = str(bg.get("name") or "")
    for part in re.split(r"[·\s/]+", name):
        part = part.strip()
        if len(part) >= 1 and part not in ("网络图", "背景", "图片") and part not in tags:
            tags.append(part[:20])
    source_type = str(bg.get("source_type") or "")
    if source_type and source_type not in tags:
        tags.append(source_type)
    return tags[:12]


def normalize_backgrounds(char: dict) -> dict:
    for bg in char.get("backgrounds") or []:
        if isinstance(bg, dict):
            bg["tags"] = derive_background_tags(bg)
            if not bg.get("source_type") and str(bg.get("image") or ""):
                bg["source_type"] = "local_image" if not str(bg["image"]).startswith("http") else "remote_image"
    return char


def normalize_outfits(char: dict) -> dict:
    labels = char.get("expression_labels") or {}
    outfits = char.get("outfits")
    if not isinstance(outfits, list) or not outfits:
        outfits = [{
            "id": "default",
            "name": "默认服装",
            "expressions": copy.deepcopy(char.get("expressions") or {}),
        }]
    normalized = []
    used_ids = set()
    for index, outfit in enumerate(outfits):
        if not isinstance(outfit, dict):
            continue
        oid = str(outfit.get("id") or "").strip() or f"outfit_{index + 1}"
        oid = re.sub(r"[^A-Za-z0-9_-]", "", oid) or f"outfit_{index + 1}"
        while oid in used_ids:
            oid = f"{oid}_2"
        used_ids.add(oid)
        expressions = outfit.get("expressions")
        if not isinstance(expressions, dict):
            expressions = {}
        normalized.append({
            "id": oid,
            "name": str(outfit.get("name") or f"服装 {index + 1}").strip()[:40],
            "expressions": {str(k): str(v) for k, v in expressions.items() if v},
        })
    if not normalized:
        normalized = [{"id": "default", "name": "默认服装", "expressions": copy.deepcopy(char.get("expressions") or {})}]
    active = str(char.get("active_outfit") or "").strip()
    if active not in {item["id"] for item in normalized}:
        active = normalized[0]["id"]
    char["outfits"] = normalized
    char["active_outfit"] = active
    active_outfit = next(item for item in normalized if item["id"] == active)
    char["expressions"] = copy.deepcopy(active_outfit["expressions"])
    char["expression_labels"] = labels
    return char


def apply_active_outfit(char: dict, outfit_id: str) -> dict:
    normalize_outfits(char)
    wanted = str(outfit_id or "").strip()
    if wanted:
        outfit = next((item for item in char.get("outfits", []) if item.get("id") == wanted), None)
        if outfit:
            char["active_outfit"] = wanted
            char["expressions"] = copy.deepcopy(outfit.get("expressions") or {})
    return char


def initialize_background_library(char: dict) -> dict:
    existing = {b.get("id") for b in char.get("backgrounds", []) if isinstance(b, dict)}
    backgrounds = list(char.get("backgrounds") or [])
    for item in DEFAULT_BACKGROUND_LIBRARY:
        if item["id"] not in existing:
            backgrounds.append(copy.deepcopy(item))
    char["backgrounds"] = backgrounds
    normalize_backgrounds(char)
    return char


class CharacterService:
    def __init__(self, storage: StorageProvider | None = None, redactor: SecretRedactor | None = None) -> None:
        self._storage = storage or LocalStorageProvider()
        self._redactor = redactor or SecretRedactor()
        self._import_lock = threading.Lock()

    def files(self, char_dir: Path) -> list[Path]:
        return self._storage.list_files(char_dir, "*.json")

    def load(self, cid: str, char_dir: Path) -> dict | None:
        cid = re.sub(r"[^A-Za-z0-9_-]", "", cid or "")
        path = Path(char_dir) / f"{cid}.json"
        if not self._storage.exists(path):
            return None
        char = self._storage.read_json(path, {})
        normalize_backgrounds(char)
        normalize_outfits(char)
        normalize_advanced(char)
        return char

    def save(self, char: dict, char_dir: Path) -> dict:
        cid = slugify(str(char.get("id") or char.get("name") or "character"))
        char["id"] = cid
        normalize_backgrounds(char)
        normalize_outfits(char)
        normalize_advanced(char)
        self._redact_sensitive_state(char)
        char.setdefault("created_at", now_iso())
        char["updated_at"] = now_iso()
        self._storage.write_json(Path(char_dir) / f"{cid}.json", char)
        return char

    def list(self, char_dir: Path) -> list[dict]:
        result = []
        for path in self.files(char_dir):
            char = self._storage.read_json(path, {})
            if not char:
                continue
            result.append({
                "id": char.get("id", path.stem),
                "name": char.get("name", path.stem),
                "subtitle": char.get("subtitle", ""),
                "identity": char.get("identity", ""),
                "avatar": (char.get("expressions") or {}).get("normal", ""),
                "default_background": char.get("default_background", "plain"),
                "updated_at": char.get("updated_at", ""),
            })
        return result

    def delete(self, char_id: str, char_dir: Path, session_dir: Path, story_dir: Path) -> dict:
        """Delete a character and its sessions/story; keep the legacy guards."""
        char_id = urllib_unquote(char_id).strip()
        if not char_id or "/" in char_id or "\\" in char_id:
            raise ValueError("无效的角色 ID")
        target = Path(char_dir) / f"{char_id}.json"
        if not self._storage.exists(target):
            raise FileNotFoundError("角色不存在")
        if len(self.files(char_dir)) <= 1:
            raise ValueError("至少保留一个角色，不能删除最后一个")
        self._storage.delete(target)
        self._storage.delete(Path(story_dir) / f"{char_id}.md")
        for session_file in self._storage.list_files(session_dir, "*.json"):
            try:
                data = self._storage.read_json(session_file, {})
                if data.get("character_id") == char_id:
                    self._storage.delete(session_file)
            except Exception:
                continue
        return {"ok": True, "deleted": char_id}

    def export_pack(self, char: dict, static_dir: Path) -> dict:
        paths = set()
        for value in (char.get("expressions") or {}).values():
            if isinstance(value, str) and value.startswith("assets/"):
                paths.add(value)
        for outfit in (char.get("outfits") or []):
            if isinstance(outfit, dict):
                for value in (outfit.get("expressions") or {}).values():
                    if isinstance(value, str) and value.startswith("assets/"):
                        paths.add(value)
        for bg in char.get("backgrounds", []):
            if isinstance(bg, dict) and isinstance(bg.get("image"), str) and bg["image"].startswith("assets/"):
                paths.add(bg["image"])
        assets = {}
        for rel in paths:
            path = safe_static_path(rel, static_dir)
            if path and path.is_file():
                assets[rel] = {
                    "mime": mimetypes.guess_type(str(path))[0] or "application/octet-stream",
                    "data": base64.b64encode(path.read_bytes()).decode("ascii"),
                }
        safe_char = copy.deepcopy(char)
        self._redact_sensitive_state(safe_char)
        return {"type": "poji-character", "version": 1, "character": safe_char, "assets": assets}

    def import_pack(self, bundle: dict, char_dir: Path, static_dir: Path) -> dict:
        if not isinstance(bundle, dict):
            raise ValueError("不是有效的角色包")
        if bundle.get("type") == "poji-character" and isinstance(bundle.get("character"), dict):
            char = copy.deepcopy(bundle["character"])
            assets = bundle.get("assets")
        elif ("type" not in bundle and isinstance(bundle.get("name"), str) and bundle["name"].strip()
              and bundle.keys() & {"id", "identity", "soul", "opening", "expressions", "outfits", "backgrounds"}):
            char = copy.deepcopy(bundle)
            assets = None
        else:
            raise ValueError("请选择 .poji.json 角色包或旧版角色 JSON")

        if assets is None:
            assets = {}
        if not isinstance(assets, dict):
            raise ValueError("角色包的素材清单格式无效")
        if char.get("expressions") is not None and not isinstance(char["expressions"], dict):
            raise ValueError("角色的表情格式无效")
        if char.get("backgrounds") is None:
            char["backgrounds"] = []
        if not isinstance(char["backgrounds"], list):
            raise ValueError("角色的背景格式无效")
        char["backgrounds"] = [bg for bg in char["backgrounds"] if isinstance(bg, dict)]
        normalize_outfits(char)

        stem = slugify(str(char.get("name") or "character"))[:48]
        with self._import_lock:
            while True:
                cid = f"{stem}-{secrets.token_hex(6)}"
                char_path = char_dir / f"{cid}.json"
                asset_rel = f"assets/characters/{cid}"
                asset_dir = safe_static_path(asset_rel, static_dir)
                if asset_dir is None:
                    raise ValueError("素材路径无效")
                if not self._storage.exists(char_path) and not asset_dir.exists():
                    break
            char["id"] = cid
            if assets:
                asset_dir.mkdir(parents=True, exist_ok=False)
            try:
                moved = {}
                for index, (rel, info) in enumerate(assets.items(), 1):
                    if not isinstance(info, dict) or not isinstance(info.get("data"), str):
                        raise ValueError(f"角色包的第 {index} 个素材格式无效")
                    try:
                        content = base64.b64decode(info["data"], validate=True)
                    except ValueError as exc:
                        raise ValueError(f"角色包的第 {index} 个素材数据有损坏") from exc
                    basename = re.split(r"[/\\]", rel)[-1]
                    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", basename).strip(".-")
                    if len(safe_name) > 80:
                        suffix = Path(safe_name).suffix[:16]
                        safe_name = Path(safe_name).stem[:64] + suffix
                    filename = f"{index}-{safe_name or 'asset'}"
                    (asset_dir / filename).write_bytes(content)
                    moved[rel] = f"{asset_rel}/{filename}"

                for outfit in char["outfits"]:
                    expressions = outfit["expressions"]
                    for expression, rel in expressions.items():
                        expressions[expression] = moved.get(rel, rel)
                for bg in char["backgrounds"]:
                    if isinstance(bg.get("image"), str):
                        bg["image"] = moved.get(bg["image"], bg["image"])
                return self.save(char, char_dir)
            except Exception:
                if assets:
                    shutil.rmtree(asset_dir, ignore_errors=True)
                raise

    def _redact_sensitive_state(self, char: dict) -> None:
        adv = char.get("advanced")
        if not isinstance(adv, dict):
            return
        for key in ("state", "variables"):
            if key in adv:
                adv[key] = self._redactor.redact(adv[key])


def urllib_unquote(value: str) -> str:
    import urllib.parse
    return urllib.parse.unquote(str(value or ""))
