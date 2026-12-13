"""单路摄像头流水线：拉流 → 采样 → 检测 → 跟踪 → 区域 → 状态机 → 事件。"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import cv2

from . import config
from .perception import Detector, IoUTracker, PresenceState, class_slug, zone_of
from .vlm import VLMVerifier

log = logging.getLogger("aicam")


class CameraWorker(threading.Thread):
    def __init__(self, cam: dict, detector: Detector, hub, tz: str):
        super().__init__(daemon=True, name=f"cam-{cam.get('id')}")
        self.cam = cam
        self.detector = detector
        self.hub = hub
        self.tz = ZoneInfo(tz)
        self.stop_event = threading.Event()

        det = cam.get("detection", {}) or {}
        self.fps = float(det.get("fps", 2))
        self.classes = det.get("classes") or None
        self.zones = cam.get("zones") or []
        self.tracker = IoUTracker(max_age=max(2.5, 2.0 / max(self.fps, 0.1)))
        self.state = PresenceState(
            hits_required=int(det.get("hits_required", 2)),
            exit_seconds=float(det.get("exit_seconds", 3)),
            stay_seconds=float(det.get("stay_seconds", 15)),
        )

        vlm_cfg = cam.get("vlm", {}) or {}
        self.vlm_triggers = set(vlm_cfg.get("trigger_on") or ["person_entered"])
        self.vlm = (
            VLMVerifier(config.VLM_URL, config.VLM_MODEL, timeout=float(vlm_cfg.get("timeout_seconds", 15)))
            if vlm_cfg.get("enabled")
            else None
        )

        self.status = {
            "running": False, "frames": 0, "detections": 0, "events": 0,
            "reconnects": 0, "last_frame_ts": 0.0, "error": None,
        }
        self._seq = 0
        self._last_det: dict[tuple, dict] = {}
        # 预览：最新带框帧（JPEG），由 API 直接吐给浏览器，不额外占摄像头连接
        self.latest_jpeg: bytes | None = None
        self.latest_ts = 0.0
        self._preview_dets: list[dict] = []

    def run(self) -> None:
        backoff = 2
        while not self.stop_event.is_set():
            try:
                self._session()
                backoff = 2
            except Exception as exc:
                self.status["error"] = str(exc)[:200]
                log.warning("[%s] stream error: %s", self.cam.get("id"), exc)
            if self.stop_event.is_set():
                break
            self.status["running"] = False
            self.status["reconnects"] += 1
            self.stop_event.wait(backoff)
            backoff = min(backoff * 2, 30)

    def _session(self) -> None:
        url = self.cam["rtsp"]["url"]
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            raise RuntimeError(f"cannot open {config.mask_url(url)}")
        self.status["running"] = True
        self.status["error"] = None
        log.info("[%s] stream opened: %s", self.cam["id"], config.mask_url(url))
        interval = 1.0 / max(self.fps, 0.1)
        next_at = 0.0
        try:
            while not self.stop_event.is_set():
                ok, frame = cap.read()
                if not ok:
                    raise RuntimeError("stream lost")
                now = time.time()
                self.status["last_frame_ts"] = now
                self._update_preview(frame, now)
                if now < next_at:
                    continue
                next_at = now + interval
                self.status["frames"] += 1
                self._process(frame, now)
        finally:
            cap.release()
            self.status["running"] = False

    def _update_preview(self, frame, now: float) -> None:
        """每 ~100ms 生成一张带检测框的预览图（约 10fps，不额外拉流）。"""
        if now - self.latest_ts < 0.5:
            return
        annotated = frame.copy()
        h, w = annotated.shape[:2]
        for det in self._preview_dets:
            bbox = det.get("bbox") or []
            if len(bbox) != 4:
                continue
            x1, y1 = int(bbox[0] * w), int(bbox[1] * h)
            x2, y2 = int(bbox[2] * w), int(bbox[3] * h)
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 220, 120), 2)
            label = f"{det['class']} {det.get('confidence', 0):.2f}"
            cv2.putText(annotated, label, (x1, max(18, y1 - 6)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.55, (0, 220, 120), 1, cv2.LINE_AA)
        # 预览降采样，避免 1440p 原图把浏览器和带宽拖垮
        if annotated.shape[1] > 960:
            scale = 960 / annotated.shape[1]
            annotated = cv2.resize(
                annotated, (960, int(annotated.shape[0] * scale)), interpolation=cv2.INTER_AREA
            )
        ok, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
        if ok:
            self.latest_jpeg = buf.tobytes()
            self.latest_ts = now

    def _process(self, frame, now: float) -> None:
        detections = self.detector.detect(frame, self.classes)
        self._preview_dets = detections
        self.status["detections"] += len(detections)
        tracked = self.tracker.update(detections, now)
        seen = set()
        for det, track_id in tracked:
            zone = zone_of(det["bbox"], self.zones)
            if zone == "outside":
                continue
            key = (self.cam["id"], zone, det["class"], track_id)
            seen.add(key)
            self._last_det[key] = det
            for suffix, extra in self.state.step(key, True, now):
                self._emit(key, det, suffix, extra, frame, now)

        for key in list(self.state.mem.keys()):
            if key[0] != self.cam["id"] or key in seen:
                continue
            det = self._last_det.get(key)
            if det is None:
                continue
            for suffix, extra in self.state.step(key, False, now):
                self._emit(key, det, suffix, extra, frame, now)

    def _emit(self, key: tuple, det: dict, suffix: str, extra: dict, frame, now: float) -> None:
        _, zone, cls, track_id = key
        event_type = f"{class_slug(cls)}_{suffix}"
        local = datetime.fromtimestamp(now, self.tz)
        self._seq += 1
        event_id = f"evt_{local.strftime('%Y%m%d_%H%M%S')}_{self._seq:04d}"
        fingerprint = hashlib.sha1(
            f"{self.cam['id']}|{zone}|{event_type}|{cls}|{track_id}".encode()
        ).hexdigest()[:12]

        perception = {"detector": "yolo11n", "vlm": None, "vlm_verified": False, "source": "local"}
        if self.vlm is not None and event_type in self.vlm_triggers:
            vlm_frame = frame
            if frame.shape[1] > 960:
                scale = 960 / frame.shape[1]
                vlm_frame = cv2.resize(frame, (960, int(frame.shape[0] * scale)), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", vlm_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
            if ok:
                perception.update(self.vlm.analyze(buf.tobytes(), [det], self.cam["id"]))

        event = {
            "event_id": event_id,
            "event_type": event_type,
            "timestamp": local.isoformat(),
            "camera": {"camera_id": self.cam["id"], "zone_id": zone},
            "object": {
                "class": cls,
                "track_id": f"t{track_id}",
                "confidence": det.get("confidence"),
                "bbox": det.get("bbox"),
                "dwell_seconds": extra.get("dwell_seconds", 0.0),
            },
            "perception": perception,
            "evidence": {"snapshot": None, "clip": None},
            "dedup": {"fingerprint": fingerprint, "merged_count": 1},
            "status": "confirmed",
            "mode": "NORMAL",
        }
        self.hub.emit(event, frame)
        self.status["events"] += 1
        log.info(
            "[%s] event %s class=%s conf=%.2f",
            self.cam["id"], event_type, cls, det.get("confidence") or 0.0,
        )


def start_workers(cameras: list[dict], detector: Detector, hub, tz: str) -> dict:
    workers = {}
    for cam in cameras:
        if not cam.get("enabled", True):
            continue
        worker = CameraWorker(cam, detector, hub, tz)
        worker.start()
        workers[cam["id"]] = worker
        log.info("camera worker started: %s", cam["id"])
    return workers
