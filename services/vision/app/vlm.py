"""本地 VLM 复核（Ollama /api/generate 兼容）。不可用时自动降级，不阻塞事件链路。"""
from __future__ import annotations

import base64
import json
import logging
import time
import urllib.request

from .debug import record_vlm

log = logging.getLogger("aicam")

PROMPT = """你是本地监控场景分析器。根据提供的摄像头图片和检测结果，判断：
1. 画面里有哪些目标；
2. 目标正在做什么；
3. 是否进入指定区域；
4. 是否存在异常情况。

要求：不推测无法确认的信息；不识别或推断人物身份；不确定时给 unknown；只输出 JSON，字段为
{"scene": string, "activity": string, "risk": "normal|warning|unknown", "needs_attention": boolean, "description": string}
不要输出任何设备控制指令。"""


class VLMVerifier:
    def __init__(self, url: str, model: str, timeout: float = 15.0):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def analyze(self, jpeg_bytes: bytes, detections: list[dict], camera_id: str) -> dict:
        summary = ", ".join(f"{d['class']}({d['confidence']:.2f})" for d in detections) or "none"
        prompt = f"{PROMPT}\n\n摄像头: {camera_id}\nYOLO 检测结果: {summary}"
        payload = {
            "model": self.model,
            "prompt": prompt,
            "images": [base64.b64encode(jpeg_bytes).decode()],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0},
        }
        started = time.time()
        entry = {
            "camera_id": camera_id,
            "model": self.model,
            "url": self.url,
            "detections": detections,
            "image_bytes": len(jpeg_bytes),
            "prompt": prompt,
            "status": "pending",
        }
        try:
            req = urllib.request.Request(
                f"{self.url}/api/generate",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
            content = json.loads(data.get("response", "{}"))
            result = {
                "vlm": self.model,
                "vlm_verified": True,
                "vlm_status": "ok",
                "scene": content.get("scene"),
                "activity": content.get("activity"),
                "risk": content.get("risk", "unknown"),
                "needs_attention": bool(content.get("needs_attention", False)),
                "description": content.get("description"),
            }
            entry.update({
                "status": "ok",
                "latency_s": round(time.time() - started, 2),
                "response": data.get("response"),
                "parsed": content,
            })
            record_vlm(entry)
            return result
        except Exception as exc:
            log.warning("vlm unavailable (%s), degrade to detector-only", exc)
            result = {"vlm": self.model, "vlm_verified": False, "vlm_status": "unavailable", "error": str(exc)[:200]}
            entry.update({
                "status": "error",
                "latency_s": round(time.time() - started, 2),
                "error": str(exc)[:500],
            })
            record_vlm(entry)
            return result