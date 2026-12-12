"""调试缓冲：VLM 交互记录与应用日志环形缓冲，供 Web UI 调试模式展示。"""
from __future__ import annotations

import collections
import logging
import threading
import time
from typing import Any

_VLM_LOGS: collections.deque = collections.deque(maxlen=300)
_APP_LOGS: collections.deque = collections.deque(maxlen=500)
_LOCK = threading.Lock()


def record_vlm(entry: dict) -> None:
    with _LOCK:
        _VLM_LOGS.appendleft({**entry, "ts": entry.get("ts") or time.time()})


def get_vlm_logs(limit: int = 50) -> list[dict]:
    with _LOCK:
        return list(_VLM_LOGS)[:limit]


def get_app_logs(limit: int = 100) -> list[str]:
    with _LOCK:
        return list(_APP_LOGS)[:limit]


class LogBufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = record.getMessage()
        with _LOCK:
            _APP_LOGS.appendleft(f"{record.levelname} {record.name}: {msg}")