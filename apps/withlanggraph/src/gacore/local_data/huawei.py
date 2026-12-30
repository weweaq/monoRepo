"""华为运动健康本地数据只读适配（数据由 connector 增量同步到 data/health.db）。"""

from __future__ import annotations

import datetime as _dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from gacore.config import Config


class DataUnavailable(Exception):
    """本地数据文件缺失或不可读。"""


def db_path(cfg: Config) -> Path:
    return cfg.huawei_db_path or (cfg.root / "data" / "health.db")


def _connect_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise DataUnavailable(f"未找到运动健康本地库：{path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        # 触发一次轻量查询，尽早暴露「文件存在但不是有效库」的问题
        conn.execute("SELECT 1 FROM hw_activities LIMIT 1").fetchall()
        return conn
    except sqlite3.Error as exc:
        raise DataUnavailable(f"运动健康本地库不可读：{exc}") from exc


def _shift_day(date: str, delta: int) -> str:
    return (_dt.date.fromisoformat(date[:10]) + _dt.timedelta(days=delta)).isoformat()


def _agg(rows: list[dict[str, Any]]) -> dict[str, Any]:
    distance = sum(float(r.get("distance_m") or 0) for r in rows)
    duration = sum(float(r.get("duration_seconds") or 0) for r in rows)
    calories = sum(float(r.get("calories") or 0) for r in rows)
    active_ms = sum(int(r.get("active_time_ms") or 0) for r in rows)
    types: dict[str, int] = {}
    for r in rows:
        key = str(r.get("activity_type")) if r.get("activity_type") is not None else "unknown"
        types[key] = types.get(key, 0) + 1
    return {
        "count": len(rows),
        "distance_m": round(distance, 1),
        "duration_seconds": round(duration, 1),
        "active_time_seconds": round(active_ms / 1000, 1),
        "calories": round(calories, 1),
        "activity_types": types,
    }


def _activity_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def fetch_day_facts(date: str, cfg: Config) -> dict[str, Any]:
    """读取截至 date（含）的运动/睡眠/恢复/能力事实，不读取未来数据。"""
    conn = _connect_ro(db_path(cfg))
    try:
        activities_today = [
            _activity_dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_activities WHERE day=? ORDER BY start_time", (date,)
            ).fetchall()
        ]

        sleep_row = conn.execute(
            "SELECT * FROM hw_sleep WHERE night_of=? ORDER BY wakeup_time DESC LIMIT 1", (date,)
        ).fetchone()
        if sleep_row is None and date == _dt.date.today().isoformat():
            sleep_row = conn.execute(
                "SELECT * FROM hw_sleep WHERE night_of<=? ORDER BY night_of DESC LIMIT 1", (date,)
            ).fetchone()
        sleep = dict(sleep_row) if sleep_row is not None else None

        metrics: dict[str, Any] = {}
        for metric in ("resting_hr", "hrv"):
            row = conn.execute(
                "SELECT * FROM hw_daily_metrics WHERE metric=? AND day<=? ORDER BY day DESC LIMIT 1",
                (metric, date),
            ).fetchone()
            if row is not None:
                item = dict(row)
                stale_days = (_dt.date.fromisoformat(date[:10]) - _dt.date.fromisoformat(item["day"])).days
                item["stale_days"] = max(0, stale_days)
                metrics[metric] = item

        week_start = _shift_day(date, -6)
        prev_week_start = _shift_day(date, -13)
        prev_week_end = _shift_day(date, -7)
        week_rows = [
            _activity_dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_activities WHERE day BETWEEN ? AND ? ORDER BY start_time",
                (week_start, date),
            ).fetchall()
        ]
        prev_week_rows = [
            _activity_dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_activities WHERE day BETWEEN ? AND ? ORDER BY start_time",
                (prev_week_start, prev_week_end),
            ).fetchall()
        ]

        perf_row = conn.execute(
            "SELECT * FROM hw_performance WHERE day<=? ORDER BY day DESC LIMIT 1", (date,)
        ).fetchone()
        performance = None
        if perf_row is not None:
            performance = dict(perf_row)
            try:
                performance["predicted_times"] = json.loads(performance.pop("predicted_times_json") or "{}")
            except json.JSONDecodeError:
                performance["predicted_times"] = {}

        personal_bests = [
            dict(r)
            for r in conn.execute(
                "SELECT activity_type, name, value, start_time, end_time FROM hw_personal_bests ORDER BY name"
            ).fetchall()
        ]

        sync_rows = conn.execute(
            "SELECT resource, watermark, last_success_at, last_error FROM sync_state"
        ).fetchall()
        sync_state = {r["resource"]: dict(r) for r in sync_rows}

        return {
            "as_of": date,
            "activities_today": activities_today,
            "sleep": sleep,
            "metrics": metrics,
            "week": {
                "start": week_start,
                "end": date,
                "summary": _agg(week_rows),
                "previous_summary": _agg(prev_week_rows),
                "previous_start": prev_week_start,
                "previous_end": prev_week_end,
            },
            "performance": performance,
            "personal_bests": personal_bests,
            "sync_state": sync_state,
        }
    finally:
        conn.close()


def fetch_recent(date: str, cfg: Config, days: int = 30) -> dict[str, Any]:
    """读取截至 date 的近 N 天运动/睡眠/指标明细（供 detail 与聊天工具）。"""
    conn = _connect_ro(db_path(cfg))
    try:
        days = max(1, min(days, 370))
        start = _shift_day(date, -(days - 1))
        activities = [
            _activity_dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_activities WHERE day BETWEEN ? AND ? ORDER BY start_time DESC",
                (start, date),
            ).fetchall()
        ]
        sleep = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_sleep WHERE night_of BETWEEN ? AND ? ORDER BY night_of DESC",
                (start, date),
            ).fetchall()
        ]
        metrics = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM hw_daily_metrics WHERE day BETWEEN ? AND ? ORDER BY day DESC, metric",
                (start, date),
            ).fetchall()
        ]
        return {
            "start": start,
            "end": date,
            "activities": activities,
            "sleep": sleep,
            "metrics": metrics,
        }
    finally:
        conn.close()
