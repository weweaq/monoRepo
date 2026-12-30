"""LangChain tools for local Huawei health data (read-only local health.db)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from langchain_core.tools import tool

from gacore.config import Config
from gacore.local_data import huawei
from gacore.runtime import as_of_day

_TZ = timezone(timedelta(hours=8))


@tool
def health_summary(days: int = 14, date: str = "") -> dict:
    """查询本地持久化的华为运动健康数据（只读、不触网）。

    数据来自定时增量同步到本地的 health.db：每日运动摘要（类型/时长/距离/
    心率/VO2max/恢复时间/训练负荷）、最近睡眠（评分/深睡/REM）、静息心率、
    HRV、近 7 天运动量对比、运动能力评估与 PB。适合回答“昨天/最近练了什么、
    睡得好吗、HRV/静息心率怎样、本周跑量比上周多吗”等问题。

    Args:
        days: 返回最近多少天的运动/睡眠/指标明细，1-90，默认 14。
        date: 基准日 YYYY-MM-DD；缺省=历史重跑的 as-of 目标日，否则=今天。

    Returns:
        成功: {ok, as_of, activities_today, sleep, metrics, week, performance,
              personal_bests, sync_state, recent: {start, end, activities, sleep, metrics}}
        失败: {"error": "data_unavailable", "message": "..."}
    """
    day = (date or "").strip() or as_of_day() or datetime.now(tz=_TZ).date().isoformat()
    cfg = Config.default()
    days = max(1, min(int(days), 90))
    try:
        facts = huawei.fetch_day_facts(day, cfg)
        recent = huawei.fetch_recent(day, cfg, days=days)
    except huawei.DataUnavailable as exc:
        return {"error": "data_unavailable", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return {"error": "query_failed", "message": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "as_of": day, **facts, "recent": recent}
