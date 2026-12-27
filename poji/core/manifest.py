"""Manifest validation for packaged plugins. Manifests never select executable code."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .plugin_protocol import PROTOCOL_VERSION
from .plugins import PluginManifest

TOKEN = re.compile(r"[a-z][a-z0-9.-]{0,79}")


def load_manifest(path: Path, entrypoint: str) -> PluginManifest:
    raw = path.read_bytes()
    if len(raw) > 8192:
        raise ValueError("插件清单超过 8 KB")
    doc = json.loads(raw)
    fields = {"id", "name", "version", "api_version", "entrypoint", "dependencies", "permissions",
              "capabilities", "events", "ui", "blocks", "config_schema"}
    if not isinstance(doc, dict) or set(doc) != fields:
        raise ValueError("插件清单字段不匹配")
    if doc["entrypoint"] != entrypoint or type(doc["api_version"]) is not int or doc["api_version"] != PROTOCOL_VERSION:
        raise ValueError("插件入口或协议版本无效")
    if not isinstance(doc["id"], str) or not TOKEN.fullmatch(doc["id"]):
        raise ValueError("插件 ID 无效")
    if not isinstance(doc["name"], str) or not 0 < len(doc["name"].strip()) <= 64:
        raise ValueError("插件名称无效")
    if not isinstance(doc["version"], str) or not re.fullmatch(r"\d+\.\d+\.\d+", doc["version"]):
        raise ValueError("插件版本必须为 major.minor.patch")
    for key in ("dependencies", "permissions", "capabilities", "events", "ui", "blocks"):
        members = doc[key]
        if (not isinstance(members, list) or len(members) > 16
                or any(not isinstance(item, str) or not TOKEN.fullmatch(item) for item in members)
                or len(set(members)) != len(members)):
            raise ValueError(f"插件清单 {key} 无效")
    if not doc["capabilities"] or set(doc["permissions"]) - {
        "presentation.local", "legacy.local-tools", "legacy.blocks", "iot.device.get-state", "iot.light.set",
    }:
        raise ValueError("插件能力或权限超出本版契约")
    if doc["config_schema"] != {"type": "object", "additionalProperties": False}:
        raise ValueError("当前内置插件仅接受空配置对象")
    return PluginManifest(
        doc["id"], doc["name"], doc["version"], doc["api_version"], entrypoint,
        tuple(doc["dependencies"]), frozenset(doc["permissions"]), frozenset(doc["capabilities"]),
        tuple(doc["events"]), tuple(doc["ui"]), tuple(doc["blocks"]),
    )


def ordered_manifests(manifests: list[PluginManifest]) -> list[PluginManifest]:
    registered = {item.id: item for item in manifests}
    if len(registered) != len(manifests):
        raise ValueError("插件 ID 重复")
    ordered: list[PluginManifest] = []
    done: set[str] = set()
    visiting: set[str] = set()
    capabilities: set[str] = set()

    def visit(item: PluginManifest) -> None:
        if item.id in visiting:
            raise ValueError("插件依赖存在循环")
        if item.id in done:
            return
        if item.capabilities & capabilities:
            raise ValueError("插件能力重复")
        visiting.add(item.id)
        for dependency in item.dependencies:
            if dependency not in registered:
                raise ValueError("插件依赖缺失")
            visit(registered[dependency])
        if item.capabilities & capabilities:
            raise ValueError("插件能力重复")
        visiting.remove(item.id)
        done.add(item.id)
        capabilities.update(item.capabilities)
        ordered.append(item)

    for manifest in manifests:
        visit(manifest)
    return ordered
