import os
from pathlib import Path

import yaml

CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "config"))
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
MODEL_PATH = os.getenv("MODEL_PATH", "models/yolo11n.onnx")

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_ENABLED = os.getenv("MQTT_ENABLED", "true").lower() != "false"

# 当前阶段只做「提示」，不执行设备动作；需要时设 ACTIONS_ENABLED=true
ACTIONS_ENABLED = os.getenv("ACTIONS_ENABLED", "false").lower() == "true"

VLM_URL = os.getenv("VLM_URL", "http://host.lima.internal:11434")
VLM_MODEL = os.getenv("VLM_MODEL", "gemma3:4b")

TZ_NAME = os.getenv("TZ", "Asia/Shanghai")
SNAPSHOT_DIR = DATA_DIR / "snapshots"
DB_PATH = DATA_DIR / "aicam.db"

TOPIC_EVENT_CREATED = "aicam/event/{camera}/created"
TOPIC_ALERT_CREATED = "aicam/alert/{camera}/created"
TOPIC_EVENT_UPDATED = "aicam/event/{camera}/updated"
TOPIC_ACTION_REQUEST = "aicam/action/{name}/request"
TOPIC_ACTION_RESULT = "aicam/action/{name}/result"
TOPIC_CAMERA_STATUS = "aicam/camera/{camera}/status"
TOPIC_SYSTEM_HEALTH = "aicam/system/health"


def _load(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def mask_url(url: str) -> str:
    """日志/报错里隐藏 RTSP 密码。"""
    if "@" not in url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.rsplit("@", 1)
    if ":" in creds:
        user = creds.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}"
    return f"{scheme}://***@{host}"


def load_cameras() -> list[dict]:
    return _load("cameras.yaml").get("cameras", []) or []


ACTIVE_RULES_PATH = DATA_DIR / "rules.yaml"


def _load_path(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def load_rules() -> list[dict]:
    # 用户应用模板/自定义后会写入 DATA_DIR/rules.yaml（可写）；否则用 CONFIG_DIR/rules.yaml（只读默认）
    data = _load_path(ACTIVE_RULES_PATH)
    if data.get("rules") is not None:
        return data.get("rules") or []
    return _load("rules.yaml").get("rules", []) or []


def save_rules(rules: list[dict]) -> None:
    ACTIVE_RULES_PATH.write_text(
        yaml.safe_dump({"rules": rules}, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def load_templates() -> list[dict]:
    data = _load("templates.yaml")
    return data.get("templates", []) or []
