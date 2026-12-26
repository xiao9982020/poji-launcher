"""Configuration constants and app paths for Poji launcher.

No side effects: paths are pure values and are created by ``AppPaths.ensure``
called from the entry point. Tests may redirect individual paths in ``app.py``;
service wrappers pass the current paths explicitly.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Local-first guarantee: the HTTP server may only bind to loopback addresses.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SERVER_VERSION = "PojiLauncher/1.0"
CORE_API_VERSION = 1


def resolve_bind_host(host: str | None) -> str:
    """Validate POJI_HOST; only loopback hosts are accepted.

    R02 security boundary: the service must only listen on the local machine.
    Existing deployments using the default (127.0.0.1) are unaffected.
    """
    value = str(host or DEFAULT_HOST).strip() or DEFAULT_HOST
    if value.lower() not in LOOPBACK_HOSTS:
        raise ValueError(
            f"POJI_HOST={value!r} 被拒绝：Poji launcher 仅允许监听本机回环地址 "
            f"({', '.join(sorted(LOOPBACK_HOSTS))})。"
        )
    return value


@dataclass(frozen=True)
class AppPaths:
    """All filesystem locations used by the app, rooted at the project dir."""

    root: Path
    data: Path
    static: Path
    characters: Path
    sessions: Path
    stories: Path
    settings_file: Path
    ssh_known_hosts: Path
    audit_log: Path

    @classmethod
    def from_root(cls, root: Path | str) -> "AppPaths":
        root_path = Path(root).resolve()
        data = root_path / "data"
        return cls(
            root=root_path,
            data=data,
            static=root_path / "static",
            characters=data / "characters",
            sessions=data / "sessions",
            stories=data / "stories",
            settings_file=data / "settings.json",
            ssh_known_hosts=data / "ssh_known_hosts.json",
            audit_log=data / "audit.log",
        )

    def ensure(self) -> None:
        for path in (self.data, self.characters, self.sessions, self.stories,
                     self.static, self.static / "assets"):
            path.mkdir(parents=True, exist_ok=True)


# Default settings. Keys/meanings are frozen for R02 (compatibility):
# - six API credentials are registered in SECRET_PATHS and masked by SettingsService;
# - local_tools.allow_any_path defaults to False (R02 security tightening; explicit
#   existing true values in data/settings.json are honoured unchanged);
# - all other defaults keep their previous values.
DEFAULT_SETTINGS = {
    "models": {
        "chat": {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "",
            "model": "deepseek-flash",
            "temperature": 0.85,
            "max_tokens": 800,
        },
        "vision": {
            "base_url": "https://api.deepseek.com",
            "api_key": "",
            "model": "deepseek-flash",
            "max_tokens": 700,
        },
    },
    "search": {
        "provider": "bing",
        "api_key": "",
        "endpoint": "",
        "max_results": 5,
    },
    "imagegen": {
        "enabled": False,
        "character_enabled": True,
        "base_url": "",
        "api_key": "",
        "model": "gpt-image-1",
    },
    "crawler": {
        "enabled": False,
        "license_filter": True,
        "auto_scene": True,
    },
    "map": {
        "tencent_key": "",
        "weather_key": "",
        "weather_host": "devapi.qweather.com",
        "default_lat": 30.5833,
        "default_lon": 114.2667,
        "default_city": "武汉",
        "auto_locate": True,
        "manual_location": None,
    },
    "behavior": {
        "save_history": True,
        "resume_last": True,
        "show_inner_os": True,
        "web_search": False,
        "search_scope": "只搜索与当前话题直接相关的中文信息，优先近一年的内容。",
        "typing_speed": 18,
        "max_history": 24,
        "memory_mode": "dialogue",
        "custom_rules": "",
        "armor_break_enabled": True,
        "armor_break_prompt": "",
        "ai_director": True,
        "idle_chat_enabled": True,
        "idle_chat_seconds": 100,
        "audio_comment_enabled": True,
        "video_comment_enabled": True,
        "video_comment_seconds": 75,
        "system_control_enabled": True,
        "character_widget_control": True,
        "strict_intent_mode": True,
    },
    "time": {"mode": "system", "utc_offset": 8},
    "user": {"name": "你"},
    "ui": {"accent": "blue", "reduce_motion": False},
    "local_tools": {
        "enabled": True,
        "root": str(Path.home()),
        "desktop": True,
        "allow_any_path": False,
    },
}

SECRET_PATHS = (
    ("models", "chat", "api_key"),
    ("models", "vision", "api_key"),
    ("search", "api_key"),
    ("imagegen", "api_key"),
    ("map", "tencent_key"),
    ("map", "weather_key"),
)

# Built-in CSS backgrounds (data compatibility: ids/tags/css unchanged).
DEFAULT_BACKGROUND_LIBRARY = [
    {"id": "room", "name": "窗边房间", "tags": ["房间", "窗边", "室内", "安静"],
     "css": "radial-gradient(120% 100% at 78% 0%, rgba(255,235,190,.9), transparent 55%), linear-gradient(155deg,#dcebf2 0%,#edf4f4 48%,#cfdfe7 100%)"},
    {"id": "seaside", "name": "海滨傍晚", "tags": ["海边", "海滨", "黄昏", "傍晚", "海风"],
     "css": "linear-gradient(180deg,#b8d8ea 0%,#dce6e6 46%,#d9c7ae 47%,#b7a58f 100%)"},
    {"id": "night", "name": "夜色天台", "tags": ["夜晚", "夜色", "天台", "星星", "月光"],
     "css": "radial-gradient(60% 50% at 72% 18%, rgba(224,238,255,.55), transparent 60%), linear-gradient(180deg,#16283b 0%,#294057 48%,#101b28 100%)"},
    {"id": "cafe", "name": "街角咖啡馆", "tags": ["咖啡", "咖啡馆", "奶茶", "室内"],
     "css": "radial-gradient(80% 70% at 18% 10%, rgba(255,232,190,.9), transparent 58%), linear-gradient(145deg,#e8d8c2 0%,#d8c4aa 55%,#b89c7e 100%)"},
    {"id": "rain", "name": "雨天窗边", "tags": ["雨", "下雨", "雨天", "窗边"],
     "css": "linear-gradient(180deg,#b9cbd4 0%,#d9e3e5 54%,#aebfc8 100%)"},
    {"id": "school", "name": "旧校舍", "tags": ["学校", "教室", "校园", "校舍"],
     "css": "linear-gradient(150deg,#d9e3dc 0%,#eef2e8 50%,#cbd8ce 100%)"},
    {"id": "park", "name": "公园长椅", "tags": ["公园", "长椅", "散步", "树"],
     "css": "linear-gradient(160deg,#cfe3d5 0%,#e8f0df 50%,#b9ccb6 100%)"},
    {"id": "city", "name": "城市街口", "tags": ["城市", "街道", "街头", "路口"],
     "css": "linear-gradient(150deg,#c9d7e3 0%,#e4edf1 55%,#9fb2c2 100%)"},
    {"id": "plain", "name": "纯色背景", "tags": ["纯色", "简洁"],
     "css": "linear-gradient(150deg,#eaf4f8 0%,#f7fbfc 100%)"},
]
DEFAULT_BACKGROUND_TAGS = {item["id"]: item["tags"] for item in DEFAULT_BACKGROUND_LIBRARY}
