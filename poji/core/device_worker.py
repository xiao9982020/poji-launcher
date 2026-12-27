"""Official devices worker using explicitly configured Home Assistant and MQTT endpoints."""
from __future__ import annotations

import ipaddress
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .plugin_worker import serve

PLUGIN = "poji.device-bridge"
CAPS = ("iot.device.get-state", "iot.light.set")
ENTITY = re.compile(r"(light|sensor|binary_sensor)\.[a-z0-9_]{1,80}")


def local_origin(value, *, allow_lan_http=False):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ValueError("endpoint must be a bare HTTP origin")
    address = ipaddress.ip_address(parsed.hostname)
    allowed = address.is_loopback or any(address in ipaddress.ip_network(cidr)
                                        for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
    if not allowed or parsed.scheme == "http" and not address.is_loopback and not allow_lan_http:
        raise ValueError("use loopback or an authorized private address over HTTPS")
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def config(path):
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        content = stream.read(32769)
    if len(content) > 32768:
        raise ValueError("设备配置超过 32 KB")
    result = json.loads(content)
    if not isinstance(result, dict):
        raise ValueError("设备配置须为对象")
    return result if result.get("enabled") is True else {}


def devices(cfg):
    entries = cfg.get("devices", [])
    if not isinstance(entries, list) or len(entries) > 30:
        raise ValueError("设备清单格式无效")
    result = {}
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("设备格式无效")
        key, entity = row.get("id"), row.get("entity")
        provider = row.get("provider", "ha")
        if (not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_-]{1,48}", key) or key in result
                or provider not in ("ha", "mqtt")):
            raise ValueError("设备编号或来源无效")
        if provider == "ha" and (not isinstance(entity, str) or not ENTITY.fullmatch(entity)):
            raise ValueError("仅接受灯光及传感器实体")
        if provider == "mqtt" and (not isinstance(entity, str) or not re.fullmatch(r"[\w/-]{3,120}", entity)):
            raise ValueError("MQTT 主题无效")
        can_set = bool(provider == "ha" and entity.startswith("light.") and row.get("manual_control") is True)
        result[key] = {"id": key, "entity": entity, "provider": provider,
                       "name": str(row.get("name") or key)[:64], "room": str(row.get("room") or "")[:64],
                       "can_set": can_set, "schema_version": 1}
    return result


def ha_request(cfg, path, body=None):
    origin = local_origin(cfg["home_assistant"]["origin"])
    token = cfg["home_assistant"]["token"]
    if not isinstance(token, str) or not token.strip() or any(c in token for c in "\r\n"):
        raise ValueError("Home Assistant credential invalid")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    request = Request(origin + path, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    with build_opener(NoRedirect(), ProxyHandler({})).open(request, timeout=2) as reply:
        raw = reply.read(262145)
    if len(raw) > 262144:
        raise ValueError("response too large")
    return json.loads(raw)


def mqtt_state(cfg, device):
    # MQTT v3.1.1 input only. Read one authenticated, fresh sample.
    import paho.mqtt.client as mqtt

    broker = cfg["mqtt"]
    host = ipaddress.ip_address(broker["host"])
    local_origin(f"https://[{host}]" if host.version == 6 else f"https://{host}")
    captured = []
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311)
    client.username_pw_set(broker["username"], broker["password"])
    client.tls_set(ca_certs=broker.get("ca_file"))

    def connected(connection, _data, _flags, reason, _properties):
        if not reason.is_failure:
            connection.subscribe(device["entity"], qos=0)

    def message(_connection, _data, item):
        if item.retain or item.topic != device["entity"] or len(item.payload) > 256:
            return
        try:
            data = json.loads(item.payload)
            observed = data["observed_at"]
            value = data["value"]
            if type(observed) in (int, float) and 0 <= time.time() - observed <= 30 and type(value) in (int, float, bool):
                captured.append({"value": str(value), "observed_at": observed, "online": True})
        except (ValueError, TypeError, KeyError):
            return

    client.on_connect = connected
    client.on_message = message
    client.connect_timeout = 2
    try:
        client.connect(str(host), int(broker.get("port", 8883)), keepalive=10)
        until = time.monotonic() + 2
        while not captured and time.monotonic() < until:
            if client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
                break
    finally:
        client.disconnect()
    return captured[0] if captured else {"value": "", "online": False, "observed_at": time.time()}


def read_state(cfg, device):
    if device["provider"] == "mqtt":
        return mqtt_state(cfg, device)
    result = ha_request(cfg, "/api/states/" + device["entity"])
    if result.get("entity_id") != device["entity"]:
        raise ValueError("device identity mismatch")
    value = str(result.get("state") or "")[:80]
    return {"value": value, "online": value not in ("unknown", "unavailable", ""), "observed_at": time.time()}


def worker(path, capability, payload):
    if capability == "core.ping" and payload == {}:
        return {"ready": True}
    if capability not in CAPS or not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
        raise ValueError("invalid device request")
    try:
        cfg = config(path)
        device = devices(cfg)[payload["id"]]
        if capability == "iot.device.get-state":
            return {"status": "observed", **read_state(cfg, device)}
        if not device["can_set"] or type(payload.get("on")) is not bool:
            return {"status": "failed"}
        target = "on" if payload["on"] else "off"
        before = read_state(cfg, device)
        if not before["online"]:
            return {"status": "failed", **before}
        if before["value"] == target:
            return {"status": "confirmed", **before}
        # One explicit target-state operation. Verify against a separate fresh observation.
        ha_request(cfg, "/api/services/light/turn_" + target, {"entity_id": device["entity"]})
        for _ in range(2):
            state = read_state(cfg, device)
            if state["online"] and state["value"] == target:
                return {"status": "confirmed", **state}
            time.sleep(0.2)
        return {"status": "unknown"}
    except Exception:
        return {"status": "unknown" if capability == "iot.light.set" else "unavailable"}


if __name__ == "__main__":
    path = Path(sys.argv[1])
    serve(PLUGIN, lambda capability, payload: worker(path, capability, payload))
