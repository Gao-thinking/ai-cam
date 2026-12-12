"""SQLite 存储：事件、提示（alert）、动作审计。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
import threading
from pathlib import Path


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(os.path.dirname(self.path) or ".").mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS events (
                    event_id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    camera_id TEXT NOT NULL,
                    zone_id TEXT,
                    object_class TEXT,
                    confidence REAL,
                    track_id TEXT,
                    snapshot TEXT,
                    payload TEXT NOT NULL
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC)")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS alerts (
                    alert_id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    level TEXT NOT NULL,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    camera_id TEXT,
                    zone_id TEXT,
                    event_id TEXT,
                    rule_id TEXT,
                    snapshot TEXT,
                    acked INTEGER NOT NULL DEFAULT 0,
                    ack_ts TEXT
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC)")
            conn.execute(
                """CREATE TABLE IF NOT EXISTS actions (
                    id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    rule_id TEXT,
                    event_id TEXT,
                    action_type TEXT,
                    status TEXT,
                    detail TEXT
                )"""
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_actions_ts ON actions(ts DESC)")

    # ---------- events ----------
    def add_event(self, ev: dict) -> None:
        obj = ev.get("object", {})
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    ev["event_id"], ev["timestamp"], ev["event_type"],
                    ev["camera"]["camera_id"], ev["camera"].get("zone_id"),
                    obj.get("class"), obj.get("confidence"), obj.get("track_id"),
                    ev.get("evidence", {}).get("snapshot"),
                    json.dumps(ev, ensure_ascii=False),
                ),
            )

    def list_events(self, limit: int = 50, camera: str | None = None, event_type: str | None = None):
        sql = "SELECT payload FROM events"
        where, args = [], []
        if camera:
            where.append("camera_id = ?")
            args.append(camera)
        if event_type:
            where.append("event_type = ?")
            args.append(event_type)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        with self._conn() as conn:
            return [json.loads(r["payload"]) for r in conn.execute(sql, args)]

    def get_event(self, event_id: str):
        with self._conn() as conn:
            row = conn.execute("SELECT payload FROM events WHERE event_id = ?", (event_id,)).fetchone()
            return json.loads(row["payload"]) if row else None

    # ---------- alerts ----------
    def add_alert(self, alert: dict) -> bool:
        """同一事件 + 同一规则只提示一次。"""
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO alerts (alert_id, ts, level, title, message, camera_id, zone_id,"
                " event_id, rule_id, snapshot, acked) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                (
                    alert["alert_id"], alert["ts"], alert["level"], alert["title"], alert["message"],
                    alert.get("camera_id"), alert.get("zone_id"), alert.get("event_id"),
                    alert.get("rule_id"), alert.get("snapshot"),
                ),
            )
            return cur.rowcount > 0

    def list_alerts(self, limit: int = 50, unacked_only: bool = False):
        sql = "SELECT * FROM alerts"
        if unacked_only:
            sql += " WHERE acked = 0"
        sql += " ORDER BY ts DESC LIMIT ?"
        with self._conn() as conn:
            return [dict(r) for r in conn.execute(sql, (limit,))]

    def ack_alert(self, alert_id: str) -> bool:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "UPDATE alerts SET acked = 1, ack_ts = ? WHERE alert_id = ? AND acked = 0",
                (_utc_now(), alert_id),
            )
            return cur.rowcount > 0

    def ack_all_alerts(self) -> int:
        with self._lock, self._conn() as conn:
            return conn.execute(
                "UPDATE alerts SET acked = 1, ack_ts = ? WHERE acked = 0", (_utc_now(),)
            ).rowcount

    def unacked_count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) c FROM alerts WHERE acked = 0").fetchone()["c"]

    # ---------- actions (预留，默认不执行) ----------
    def record_action(self, action_id: str, rule_id: str, event_id: str, action_type: str) -> bool:
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO actions (id, ts, rule_id, event_id, action_type, status, detail) "
                "VALUES (?,?,?,?,?,'pending','')",
                (action_id, _utc_now(), rule_id, event_id, action_type),
            )
            return cur.rowcount > 0

    def finish_action(self, action_id: str, status: str, detail: str = "") -> None:
        with self._lock, self._conn() as conn:
            conn.execute("UPDATE actions SET status = ?, detail = ? WHERE id = ?", (status, detail[:500], action_id))

    def list_actions(self, limit: int = 50):
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM actions ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    # ---------- stats ----------
    def stats(self) -> dict:
        with self._conn() as conn:
            total = conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
            today = conn.execute(
                "SELECT COUNT(*) c FROM events WHERE date(ts, 'localtime') = date('now', 'localtime')"
            ).fetchone()["c"]
            by_type = {
                r["event_type"]: r["c"]
                for r in conn.execute("SELECT event_type, COUNT(*) c FROM events GROUP BY event_type")
            }
            alerts_total = conn.execute("SELECT COUNT(*) c FROM alerts").fetchone()["c"]
            alerts_unacked = conn.execute("SELECT COUNT(*) c FROM alerts WHERE acked = 0").fetchone()["c"]
        return {
            "events_total": total,
            "events_today": today,
            "events_by_type": by_type,
            "alerts_total": alerts_total,
            "alerts_unacked": alerts_unacked,
        }
