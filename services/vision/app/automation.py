"""规则引擎 + 动作执行（白名单、幂等、冷却、审计）。"""
from __future__ import annotations

import json
import logging
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("aicam")


def resolve(ctx: dict, path: str):
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def compare(actual, operator: str, expected) -> bool:
    if actual is None:
        return False
    try:
        if operator == "eq":
            return actual == expected
        if operator == "neq":
            return actual != expected
        if operator == "gte":
            return float(actual) >= float(expected)
        if operator == "lte":
            return float(actual) <= float(expected)
        if operator == "in":
            return actual in expected
        if operator == "between":
            lo, hi = float(expected[0]), float(expected[1])
            value = float(actual)
            if lo <= hi:
                return lo <= value <= hi
            return value >= lo or value <= hi  # 跨午夜，如 22 → 6
    except (TypeError, ValueError):
        return False
    return False


def fill_template(value, event: dict):
    """把 ${event_id}/${confidence}/${dwell} 等占位符替换成事件字段。"""
    if isinstance(value, str):
        confidence = (event.get("object", {}) or {}).get("confidence") or 0.0
        dwell = (event.get("object", {}) or {}).get("dwell_seconds") or 0.0
        return (
            value.replace("${event_id}", event["event_id"])
            .replace("${event_type}", event["event_type"])
            .replace("${camera_id}", event["camera"]["camera_id"])
            .replace("${zone_id}", str(event["camera"].get("zone_id") or ""))
            .replace("${confidence}", f"{confidence:.2f}")
            .replace("${dwell}", f"{dwell:.0f}")
        )
    if isinstance(value, dict):
        return {k: fill_template(v, event) for k, v in value.items()}
    if isinstance(value, list):
        return [fill_template(v, event) for v in value]
    return value


def build_alert(rule: dict, event: dict) -> dict:
    """规则命中 → 一条用户可见的提示（不再直接控制设备）。"""
    conf = rule.get("alert", {}) or {}
    return {
        "alert_id": f"{event['event_id']}:{rule['rule_id']}",
        "ts": event["timestamp"],
        "level": conf.get("level", "info"),
        "title": fill_template(conf.get("title") or rule.get("name") or rule["rule_id"], event),
        "message": fill_template(
            conf.get("message") or f"{event['event_type']} @ {event['camera']['camera_id']}", event
        ),
        "camera_id": event["camera"]["camera_id"],
        "zone_id": event["camera"].get("zone_id"),
        "event_id": event["event_id"],
        "rule_id": rule["rule_id"],
        "snapshot": event.get("evidence", {}).get("snapshot"),
    }


class RulesEngine:
    def __init__(self, rules: list[dict], tz_name: str = "Asia/Shanghai"):
        self.rules = rules
        self.tz = ZoneInfo(tz_name)
        self._last_hit: dict[str, float] = {}
        self._hourly: dict[str, list] = {}

    def _leaf(self, cond: dict, ctx: dict) -> bool:
        return compare(resolve(ctx, cond.get("field", "")), cond.get("operator", "eq"), cond.get("value"))

    def _conditions_ok(self, cond, ctx: dict) -> bool:
        if not cond:
            return True
        if "field" in cond:
            return self._leaf(cond, ctx)
        if "all" in cond:
            return all(self._conditions_ok(c, ctx) for c in cond["all"])
        if "any" in cond:
            return any(self._conditions_ok(c, ctx) for c in cond["any"])
        return True

    def _cooldown_ok(self, rule: dict, now: float) -> bool:
        rid = rule["rule_id"]
        debounce = rule.get("debounce", {}) or {}
        cooldown = float(debounce.get("cooldown_seconds", 0) or 0)
        if now - self._last_hit.get(rid, 0.0) < cooldown:
            return False
        max_per_hour = int(debounce.get("max_triggers_per_hour", 0) or 0)
        if max_per_hour:
            bucket = int(now // 3600)
            state = self._hourly.get(rid)
            if not state or state[0] != bucket:
                state = [bucket, 0]
                self._hourly[rid] = state
            if state[1] >= max_per_hour:
                return False
            state[1] += 1
        self._last_hit[rid] = now
        return True

    def match(self, event: dict, now: float | None = None) -> list[dict]:
        now = now if now is not None else datetime.now().timestamp()
        local = datetime.fromtimestamp(now, self.tz)
        ctx = {
            "event": event,
            "time": {"hour": local.hour, "weekday": local.weekday(), "iso": local.isoformat()},
        }
        matched = []
        for rule in sorted(self.rules, key=lambda r: -int(r.get("priority", 0) or 0)):
            if not rule.get("enabled", True):
                continue
            trigger = rule.get("trigger", {}) or {}
            if trigger.get("event_types") and event["event_type"] not in trigger["event_types"]:
                continue
            if trigger.get("camera_ids") and event["camera"]["camera_id"] not in trigger["camera_ids"]:
                continue
            if trigger.get("zones") and event["camera"].get("zone_id") not in trigger["zones"]:
                continue
            if not self._conditions_ok(rule.get("conditions"), ctx):
                continue
            if not self._cooldown_ok(rule, now):
                continue
            matched.append(rule)
        return matched


class ActionExecutor:
    """动作执行：只允许白名单类型，幂等键落库，失败留痕。"""

    ALLOWED = {"mqtt.publish", "webhook.post"}

    def __init__(self, store, mqtt=None):
        self.store = store
        self.mqtt = mqtt

    def _fill(self, value, event: dict):
        return fill_template(value, event)

    def _dispatch(self, action: dict, event: dict) -> str:
        atype = action["type"]
        if atype == "mqtt.publish":
            if self.mqtt is None:
                raise RuntimeError("mqtt unavailable")
            topic = self._fill(action["topic"], event)
            self.mqtt.publish(topic, self._fill(action.get("payload", {}), event), qos=int(action.get("qos", 1)))
            return topic
        if atype == "webhook.post":
            url = self._fill(action["url"], event)
            body = json.dumps(self._fill(action.get("body", {}), event), ensure_ascii=False).encode()
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Content-Type": "application/json", **(action.get("headers") or {})},
            )
            with urllib.request.urlopen(req, timeout=float(action.get("timeout", 5))) as resp:
                return f"{url} -> {resp.status}"
        raise RuntimeError(f"unsupported action: {atype}")

    def execute(self, rule: dict, event: dict) -> None:
        for index, action in enumerate(rule.get("actions", []) or []):
            atype = action.get("type", "unknown")
            action_id = f"{event['event_id']}:{rule['rule_id']}:{index}:{atype}"
            if not self.store.record_action(action_id, rule["rule_id"], event["event_id"], atype):
                continue  # 幂等：已经执行过
            if atype not in self.ALLOWED:
                self.store.finish_action(action_id, "blocked", "action type not allowed")
                log.warning("blocked action type %s in rule %s", atype, rule["rule_id"])
                continue
            try:
                detail = self._dispatch(action, event)
                self.store.finish_action(action_id, "ok", detail)
                log.info("action ok rule=%s type=%s %s", rule["rule_id"], atype, detail)
            except Exception as exc:  # 断网/下游故障都不能拖垮感知链路
                self.store.finish_action(action_id, "failed", str(exc))
                log.warning("action failed rule=%s type=%s err=%s", rule["rule_id"], atype, exc)
