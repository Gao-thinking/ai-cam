"""MQTT 总线 + 事件中枢：落库 → 发布 → 匹配规则 → 执行动作。"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

import cv2
import paho.mqtt.client as mqtt

from . import config
from .automation import ActionExecutor, RulesEngine, build_alert

log = logging.getLogger("aicam")


class MqttBus:
    def __init__(self, host: str, port: int, client_id: str | None = None):
        self.connected = False
        if not client_id:
            client_id = f"aicam-vision-{os.getpid()}"
        try:
            self.client = mqtt.Client(
                mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv311
            )
        except Exception:  # paho 1.x
            self.client = mqtt.Client(client_id=client_id)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(1, 30)
        try:
            self.client.connect_async(host, port, keepalive=30)
            self.client.loop_start()
        except Exception as exc:
            log.warning("mqtt init failed: %s", exc)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = (getattr(reason_code, "value", reason_code) == 0)
        log.info("mqtt connected=%s", self.connected)

    def _on_disconnect(self, *args, **kwargs):
        self.connected = False

    def publish(self, topic: str, payload, qos: int = 1, retain: bool = False) -> None:
        if not self.connected:
            raise RuntimeError("mqtt not connected")
        data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        info = self.client.publish(topic, data, qos=qos, retain=retain)
        if info.rc != 0:
            raise RuntimeError(f"publish rc={info.rc}")

    def close(self) -> None:
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            pass


class EventHub:
    def __init__(self, store, rules: list[dict], mqtt: MqttBus | None, snapshot_dir: Path, tz: str):
        self.store = store
        self.engine = RulesEngine(rules, tz)
        self.mqtt = mqtt
        self.actions = ActionExecutor(store, mqtt)
        self.snapshot_dir = Path(snapshot_dir)
        self._lock = threading.Lock()
        self.matched_total = 0
        self.alerts_created = 0

    def save_snapshot(self, event_id: str, frame) -> str | None:
        if frame is None:
            return None
        now = time.localtime()
        day_dir = self.snapshot_dir / time.strftime("%Y/%m/%d", now)
        day_dir.mkdir(parents=True, exist_ok=True)
        name = f"{event_id}.jpg"
        path = day_dir / name
        try:
            cv2.imwrite(str(path), frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        except Exception as exc:
            log.warning("snapshot write failed: %s", exc)
            return None
        return str(path.relative_to(self.snapshot_dir.parent))

    def emit(self, event: dict, frame=None) -> list[dict]:
        event["evidence"]["snapshot"] = self.save_snapshot(event["event_id"], frame)
        self.store.add_event(event)
        if self.mqtt is not None:
            try:
                self.mqtt.publish(
                    config.TOPIC_EVENT_CREATED.format(camera=event["camera"]["camera_id"]), event
                )
            except Exception as exc:
                log.debug("event publish skipped: %s", exc)
        matched: list[dict] = []
        with self._lock:
            matched = self.engine.match(event)
            self.matched_total += len(matched)
            for rule in matched:
                alert = build_alert(rule, event)
                if self.store.add_alert(alert):
                    self.alerts_created += 1
                    log.info("alert [%s] %s", alert["level"], alert["title"])
                    if self.mqtt is not None:
                        try:
                            self.mqtt.publish(
                                config.TOPIC_ALERT_CREATED.format(camera=alert["camera_id"]), alert
                            )
                        except Exception as exc:
                            log.debug("alert publish skipped: %s", exc)
                # 当前阶段只提示，不自动控制设备
                if config.ACTIONS_ENABLED:
                    self.actions.execute(rule, event)
        if matched:
            log.info(
                "event=%s matched rules=%s",
                event["event_type"], [r["rule_id"] for r in matched],
            )
        return matched
