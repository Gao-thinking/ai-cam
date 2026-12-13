import asyncio
import json
import logging
import os
import time
import urllib.request

os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

from contextlib import asynccontextmanager  # noqa: E402
from pathlib import Path  # noqa: E402
import threading  # noqa: E402

from fastapi import FastAPI, HTTPException, Query, Response  # noqa: E402
from fastapi.responses import FileResponse, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from . import config  # noqa: E402
from .bus import EventHub, MqttBus  # noqa: E402
from .perception import Detector  # noqa: E402
from .debug import LogBufferHandler, get_app_logs, get_vlm_logs  # noqa: E402
from .pipeline import CameraWorker, start_workers  # noqa: E402
from .store import Store  # noqa: E402

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s",
)
log = logging.getLogger("aicam")

SNAPSHOT_ROOT = config.DATA_DIR / "snapshots"
SNAPSHOT_ROOT.mkdir(parents=True, exist_ok=True)
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class Runtime:
    def __init__(self) -> None:
        self.store = Store(config.DB_PATH)
        self.cameras = config.load_cameras()
        self.rules = config.load_rules()
        self.mqtt = MqttBus(config.MQTT_HOST, config.MQTT_PORT) if config.MQTT_ENABLED else None
        self.detector = Detector(config.MODEL_PATH, conf=0.40)
        self.hub = EventHub(self.store, self.rules, self.mqtt, SNAPSHOT_ROOT, config.TZ_NAME)
        self.workers = start_workers(self.cameras, self.detector, self.hub, config.TZ_NAME)
        self._worker_lock = threading.Lock()
        self._rules_lock = threading.Lock()
        self._vlm_cache: dict = {"ts": 0.0, "data": None}

    def camera_conf(self, camera_id: str) -> dict | None:
        return next((c for c in self.cameras if c.get("id") == camera_id), None)

    def start_camera(self, camera_id: str) -> None:
        with self._worker_lock:
            if camera_id in self.workers:
                return
            cam = self.camera_conf(camera_id)
            if cam is None:
                raise KeyError(camera_id)
            worker = CameraWorker(cam, self.detector, self.hub, config.TZ_NAME)
            worker.start()
            self.workers[camera_id] = worker
            log.info("camera worker started on demand: %s", camera_id)

    def stop_camera(self, camera_id: str) -> None:
        with self._worker_lock:
            worker = self.workers.pop(camera_id, None)
            if worker is not None:
                worker.stop_event.set()
                worker.join(timeout=5)
                log.info("camera worker stopped: %s", camera_id)

    def vlm_status(self) -> dict:
        import json
        import time
        import urllib.request

        now = time.time()
        cache = self._vlm_cache
        if cache.get("data") is not None and now - cache["ts"] < 30:
            ping = cache["data"]
        else:
            url = config.VLM_URL.rstrip("/")
            try:
                with urllib.request.urlopen(url + "/api/tags", timeout=3) as resp:
                    data = json.loads(resp.read().decode())
                names = [m.get("name") for m in (data.get("models") or [])]
                ping = {
                    "reachable": True,
                    "model_available": config.VLM_MODEL in names,
                    "error": None,
                }
            except Exception as exc:
                ping = {"reachable": False, "model_available": False, "error": str(exc)[:200]}
            self._vlm_cache = {"ts": now, "data": ping}
        cameras_using = [c["id"] for c in self.cameras if (c.get("vlm") or {}).get("enabled")]
        if not cameras_using:
            return {
                "model": config.VLM_MODEL,
                "url": config.VLM_URL,
                "reachable": False,
                "model_available": False,
                "error": "disabled",
                "cameras": cameras_using,
            }
        return {
            "model": config.VLM_MODEL,
            "url": config.VLM_URL,
            "reachable": ping["reachable"],
            "model_available": ping.get("model_available", False),
            "error": ping.get("error"),
            "cameras": cameras_using,
        }

    def reload_rules(self, rules: list[dict]) -> None:
        import yaml as _y  # noqa
        with self._rules_lock:
            config.save_rules(rules)
            self.rules = config.load_rules()
            from .automation import RulesEngine
            self.hub.engine = RulesEngine(self.rules, config.TZ_NAME)
            log.info("rules reloaded: %d", len(self.rules))

    def camera_status(self) -> list[dict]:
        out = []
        for cam in self.cameras:
            worker = self.workers.get(cam["id"])
            status = dict(worker.status) if worker else {"running": False, "enabled": False}
            if worker and status.get("last_frame_ts"):
                status["last_frame_age_s"] = round(__import__("time").time() - status["last_frame_ts"], 1)
            out.append({
                "camera_id": cam["id"],
                "name": cam.get("name"),
                "enabled": cam.get("enabled", True),
                "vlm_enabled": bool((cam.get("vlm") or {}).get("enabled")),
                "zones": [z.get("id") for z in cam.get("zones") or []],
                **status,
            })
        return out


runtime: Runtime | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global runtime
    handler = LogBufferHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    runtime = Runtime()
    log.info(
        "runtime ready: cameras=%s rules=%s mqtt=%s",
        [c["id"] for c in runtime.cameras],
        len(runtime.rules),
        bool(runtime.mqtt),
    )
    yield
    for worker in runtime.workers.values():
        worker.stop_event.set()
    if runtime.mqtt:
        runtime.mqtt.close()


app = FastAPI(title="AI Cam · 本地监控感知与自动化", version="0.1.0", lifespan=lifespan)
app.mount("/snapshots", StaticFiles(directory=str(SNAPSHOT_ROOT)), name="snapshots")


def _rt() -> Runtime:
    if runtime is None:
        raise HTTPException(status_code=503, detail="runtime not ready")
    return runtime


@app.get("/")
def index():
    page = WEB_DIR / "index.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="web ui not found")
    return FileResponse(page)


@app.get("/api/v1/alerts")
def alerts(limit: int = Query(50, ge=1, le=200), unacked_only: bool = False):
    rt = _rt()
    return {"items": rt.store.list_alerts(limit=limit, unacked_only=unacked_only), "unacked": rt.store.unacked_count()}


@app.post("/api/v1/alerts/ack-all")
def ack_all_alerts():
    return {"ok": True, "acked": _rt().store.ack_all_alerts()}


@app.post("/api/v1/alerts/{alert_id}/ack")
def ack_alert(alert_id: str):
    if not _rt().store.ack_alert(alert_id):
        raise HTTPException(status_code=404, detail="alert not found or already acked")
    return {"ok": True}


@app.get("/api/v1/ui/summary")
def ui_summary(limit: int = Query(30, ge=1, le=200)):
    """首页一次拉全：摄像头 / 提示 / 事件 / 规则 / 统计。"""
    rt = _rt()
    return {
        "cameras": rt.camera_status(),
        "alerts": rt.store.list_alerts(limit=limit),
        "unacked": rt.store.unacked_count(),
        "events": rt.store.list_events(limit=limit),
        "rules": [
            {
                "rule_id": r.get("rule_id"),
                "name": r.get("name"),
                "enabled": r.get("enabled", True),
                "level": (r.get("alert") or {}).get("level", "info"),
            }
            for r in rt.rules
        ],
        "stats": rt.store.stats(),
        "actions_enabled": config.ACTIONS_ENABLED,
        "mqtt_connected": bool(rt.mqtt and rt.mqtt.connected),
        "vlm": rt.vlm_status(),
    }


@app.get("/api/v1/health")
def health():
    rt = _rt()
    cameras = rt.camera_status()
    return {
        "status": "ok" if any(c.get("running") for c in cameras) else "degraded",
        "cameras": cameras,
        "mqtt_connected": bool(rt.mqtt and rt.mqtt.connected),
        "rules_loaded": len(rt.rules),
        "vlm": rt.vlm_status(),
        "stats": rt.store.stats(),
    }


@app.get("/api/v1/cameras")
def cameras():
    return _rt().camera_status()


@app.post("/api/v1/cameras/{camera_id}/start")
def camera_start(camera_id: str):
    rt = _rt()
    if rt.camera_conf(camera_id) is None:
        raise HTTPException(status_code=404, detail="camera not found")
    rt.start_camera(camera_id)
    return {"ok": True, "camera_id": camera_id, "running": camera_id in rt.workers}


@app.post("/api/v1/cameras/{camera_id}/stop")
def camera_stop(camera_id: str):
    _rt().stop_camera(camera_id)
    return {"ok": True, "camera_id": camera_id}


@app.get("/api/v1/cameras/{camera_id}/snapshot.jpg")
def camera_snapshot(camera_id: str):
    worker = _rt().workers.get(camera_id)
    if worker is None or not worker.latest_jpeg:
        raise HTTPException(status_code=404, detail="no frame available")
    return Response(worker.latest_jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/v1/cameras/{camera_id}/stream.mjpg")
async def camera_stream(camera_id: str):
    """MJPEG 实时预览（复用已解码的最新帧，不额外建立摄像头连接）。"""
    rt = _rt()

    async def frames():
        last = 0.0
        while rt.camera_conf(camera_id) is not None:
            worker = rt.workers.get(camera_id)
            if worker is not None and worker.latest_jpeg and worker.latest_ts != last:
                last = worker.latest_ts
                jpeg = worker.latest_jpeg
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpeg)).encode()
                    + b"\r\n\r\n"
                    + jpeg
                    + b"\r\n"
                )
            await asyncio.sleep(0.1)

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")


@app.get("/api/v1/events")
def events(
    limit: int = Query(50, ge=1, le=500),
    camera: str | None = None,
    event_type: str | None = None,
):
    return {"items": _rt().store.list_events(limit=limit, camera=camera, event_type=event_type)}


@app.get("/api/v1/events/{event_id}")
def event_detail(event_id: str):
    event = _rt().store.get_event(event_id)
    if not event:
        raise HTTPException(status_code=404, detail="event not found")
    return event


@app.get("/api/v1/rules")
def rules():
    return {"items": _rt().rules}


@app.get("/api/v1/templates")
def templates():
    return {"items": config.load_templates()}


@app.get("/api/v1/templates/{template_id}")
def template_detail(template_id: str):
    for t in config.load_templates():
        if t.get("id") == template_id:
            return t
    raise HTTPException(status_code=404, detail="template not found")


@app.post("/api/v1/templates/{template_id}/apply")
def apply_template(template_id: str):
    rt = _rt()
    for t in config.load_templates():
        if t.get("id") == template_id:
            rt.reload_rules(t.get("rules") or [])
            return {"ok": True, "template_id": template_id, "rules": len(rt.rules)}
    raise HTTPException(status_code=404, detail="template not found")


@app.post("/api/v1/rules/custom")
def add_custom_rule(rule: dict):
    rt = _rt()
    rid = rule.get("rule_id") or f"custom_{int(__import__('time').time())}"
    rule["rule_id"] = rid
    new_rules = list(rt.rules) + [rule]
    rt.reload_rules(new_rules)
    return {"ok": True, "rule_id": rid, "rules": len(rt.rules)}


@app.post("/api/v1/rules/reset")
def reset_rules():
    rt = _rt()
    try:
        config.ACTIVE_RULES_PATH.unlink(missing_ok=True)
    except Exception:
        pass
    rt.reload_rules(config.load_rules())
    return {"ok": True, "rules": len(rt.rules)}


@app.post("/api/v1/rules/natural")
def create_rule_from_text(payload: dict):
    text = (payload.get("text") or "").strip() if isinstance(payload, dict) else ""
    if not text:
        raise HTTPException(status_code=400, detail="text required")

    ALLOWED_EVENTS = {
        "person_entered", "person_stayed", "person_left",
        "cat_entered", "dog_entered", "car_entered",
    }
    ALLOWED_LEVELS = {"info", "warning", "critical"}

    prompt = (
        "你是监控告警规则生成器。根据用户自然语言描述，输出一个 JSON 对象，表示一条监控告警规则。\n"
        "只输出 JSON，不要任何解释文字。\n\n"
        "允许的事件类型 event_types: person_entered, person_stayed, person_left, cat_entered, dog_entered, car_entered\n"
        "允许的告警级别 level: info, warning, critical\n"
        "允许的条件字段 field: event.object.confidence, event.object.dwell_seconds, time.hour\n"
        "允许的运算符 operator: gte, lte, eq, between, in\n\n"
        "JSON schema:\n"
        '{"rule_id": "英文小写+下划线唯一id", "name": "中文名称", "enabled": true, "priority": 100, '
        '"trigger": {"event_types": ["..."], "camera_ids": ["front_door"]}, '
        '"conditions": {"all": [{"field": "...", "operator": "...", "value": 0}]}, '
        '"debounce": {"cooldown_seconds": 60, "max_triggers_per_hour": 20}, '
        '"alert": {"level": "warning", "title": "标题（可含emoji）", "message": "内容，支持 ${confidence} ${dwell} ${camera_id}"}}\n\n'
        "如果没有明确条件，conditions.all 可为空数组。\n\n"
        "示例：\n"
        "输入：\"晚上有人在门口停留超过30秒就告警\"\n"
        "输出：{\"rule_id\":\"night_long_stay\",\"name\":\"夜间门口停留超时\",\"enabled\":true,\"priority\":200,\"trigger\":{\"event_types\":[\"person_stayed\"],\"camera_ids\":[\"front_door\"]},\"conditions\":{\"all\":[{\"field\":\"event.object.dwell_seconds\",\"operator\":\"gte\",\"value\":30},{\"field\":\"time.hour\",\"operator\":\"between\",\"value\":[22,6]}]},\"debounce\":{\"cooldown_seconds\":120,\"max_triggers_per_hour\":10},\"alert\":{\"level\":\"critical\",\"title\":\"🚨 夜间门口停留\",\"message\":\"有人在门口停留 ${dwell} 秒\"}}\n\n"
        "用户描述：" + text
    )

    body = {
        "model": config.VLM_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
    }
    try:
        req = urllib.request.Request(
            f"{config.VLM_URL.rstrip('/')}/api/generate",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode())
        raw = data.get("response", "{}")
        try:
            rule = json.loads(raw)
        except Exception:
            start = raw.find("{")
            end = raw.rfind("}")
            if start < 0 or end < 0:
                raise ValueError("AI 未返回有效 JSON")
            rule = json.loads(raw[start:end + 1])
    except Exception as exc:
        detail = str(exc)
        try:
            if hasattr(exc, "read"):
                detail = exc.read().decode()[:500]
        except Exception:
            pass
        log.warning("natural rule AI error: %s", detail)
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {detail[:300]}")

    if isinstance(rule, dict) and isinstance(rule.get("rules"), list) and rule["rules"]:
        rule = rule["rules"][0]
    if not isinstance(rule, dict):
        raise HTTPException(status_code=502, detail="AI 返回格式错误")

    # normalize trigger
    trigger = rule.get("trigger") if isinstance(rule.get("trigger"), dict) else {}
    evs = trigger.get("event_types") if isinstance(trigger.get("event_types"), list) else []
    evs = [e for e in evs if e in ALLOWED_EVENTS] or ["person_entered"]
    trigger["event_types"] = evs
    if isinstance(trigger.get("camera_ids"), list) and trigger["camera_ids"]:
        pass
    else:
        trigger.pop("camera_ids", None)
    rule["trigger"] = trigger

    # conditions
    cond = rule.get("conditions") if isinstance(rule.get("conditions"), dict) else {"all": []}
    allc = cond.get("all") if isinstance(cond.get("all"), list) else []
    norm_all = []
    for c in allc:
        if not isinstance(c, dict):
            continue
        field = c.get("field")
        op = c.get("operator")
        val = c.get("value")
        if not field or not op:
            continue
        norm_all.append({"field": field, "operator": op, "value": val})
    rule["conditions"] = {"all": norm_all}

    # debounce
    db = rule.get("debounce") if isinstance(rule.get("debounce"), dict) else {}
    try:
        cooldown = int(db.get("cooldown_seconds", 60))
    except (TypeError, ValueError):
        cooldown = 60
    try:
        maxh = int(db.get("max_triggers_per_hour", 20))
    except (TypeError, ValueError):
        maxh = 20
    rule["debounce"] = {"cooldown_seconds": cooldown, "max_triggers_per_hour": maxh}

    # alert
    alert = rule.get("alert") if isinstance(rule.get("alert"), dict) else {}
    level = alert.get("level") if alert.get("level") in ALLOWED_LEVELS else "warning"
    title = str(alert.get("title") or rule.get("name") or "AI 规则")
    message = str(alert.get("message") or "${camera_id}")
    rule["alert"] = {"level": level, "title": title, "message": message}

    rule["name"] = str(rule.get("name") or title)
    try:
        rule["priority"] = int(rule.get("priority", 100))
    except (TypeError, ValueError):
        rule["priority"] = 100
    rule["enabled"] = True

    # unique id
    rt = _rt()
    existing = {r.get("rule_id") for r in rt.rules}
    rid = (rule.get("rule_id") or "ai_rule")
    rid = str(rid).strip().lower().replace(" ", "_") or "ai_rule"
    if rid in existing:
        rid = f"{rid}_{int(time.time())}"
    rule["rule_id"] = rid

    new_rules = list(rt.rules) + [rule]
    rt.reload_rules(new_rules)
    log.info("natural rule created: %s", rid)
    return {"ok": True, "rule": rule, "rules": len(rt.rules)}


@app.delete("/api/v1/rules/{rule_id}")
def delete_rule(rule_id: str):
    rt = _rt()
    new_rules = [r for r in rt.rules if r.get("rule_id") != rule_id]
    if len(new_rules) == len(rt.rules):
        raise HTTPException(status_code=404, detail="rule not found")
    rt.reload_rules(new_rules)
    return {"ok": True, "rules": len(rt.rules)}


@app.get("/api/v1/actions")
def actions(limit: int = Query(50, ge=1, le=500)):
    return {"items": _rt().store.list_actions(limit=limit)}


@app.get("/api/v1/debug/vlm")
def debug_vlm(limit: int = Query(50, ge=1, le=200)):
    return {"items": get_vlm_logs(limit)}


@app.get("/api/v1/debug/logs")
def debug_logs(limit: int = Query(100, ge=1, le=500)):
    return {"items": get_app_logs(limit)}


@app.get("/api/v1/stats")
def stats():
    rt = _rt()
    data = rt.store.stats()
    data["matched_rules_total"] = rt.hub.matched_total
    return data
