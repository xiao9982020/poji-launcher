"""Offline edge-rule simulator. It controls only its own simulated indicator."""
from __future__ import annotations

import math
import time

from .state import StateKey, StateConflict


class EdgeSimulator:
    KEY = StateKey("plugin", "edge-simulation", "runtime")

    def __init__(self, state, clock=time.time):
        self.state = state
        self.clock = clock

    def view(self):
        row = self.state.get(self.KEY)
        return {"simulated": True, "revision": row.version if row else 0,
                "state": row.value if row else {"rule": None, "output": False, "events": [], "paused": True}}

    def update(self, body):
        view = self.view()
        state = view["state"]
        version = view["revision"]
        op = body["op"]
        if op in ("deploy", "rollback", "pause") and body.get("confirmed") is not True:
            raise ValueError("请先确认模拟规则操作")
        if op == "deploy":
            rule = body["rule"]
            now = self.clock()
            if (not isinstance(rule, dict) or set(rule) != {"schema_version", "threshold", "expires"}
                    or type(rule["schema_version"]) is not int or rule["schema_version"] != 1
                    or type(rule["threshold"]) not in (int, float) or not -30 <= rule["threshold"] <= 70
                    or type(rule["expires"]) is not int or not now < rule["expires"] <= now + 86400):
                raise ValueError("规则须为有效期至多 24 小时的模拟温度阈值")
            state["previous"], state["rule"] = state["rule"], rule
            state["paused"] = False
            state["output"] = False
        elif op == "rollback":
            state["previous"], state["rule"] = state["rule"], state.get("previous")
            state["output"] = False
            state["paused"] = True
        elif op == "pause":
            state["paused"], state["output"] = True, False
        elif op == "sample":
            value, sample = body["value"], body["sample"]
            if (type(value) not in (int, float) or not math.isfinite(value) or not -60 <= value <= 100
                    or not isinstance(sample, str) or not 1 <= len(sample) <= 64):
                raise ValueError("模拟读数无效")
            if sample in state["events"]:
                return view
            now = self.clock()
            rule = state["rule"]
            state["output"] = bool(rule and not state["paused"] and now >= 1700000000 and now < rule["expires"]
                                   and value >= rule["threshold"])
            state["events"] = (state["events"] + [sample])[-40:]
        else:
            raise ValueError("未知模拟操作")
        stored = self.state.put(self.KEY, state, expected_version=version)
        return {"simulated": True, "revision": stored.version, "state": stored.value}
