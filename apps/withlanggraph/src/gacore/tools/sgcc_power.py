"""LangChain tools for local electricity data (read-only sgcc-power history.db)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from langchain_core.tools import tool

from gacore.config import Config
from gacore.local_data import sgcc
from gacore.runtime import as_of_day

_TZ = timezone(timedelta(hours=8))


@tool
def electricity_summary(days: int = 7, date: str = "") -> dict:
    """查询本地持久化的网上国网电费/用电数据（只读、不触网）。

    数据来自 sgcc-power 的增量本地库：每日用电量（总量/峰/谷/平/尖）、
    月账单、当前余额/待缴、近期缴费记录。适合回答“昨天/最近用了多少电、
    本月电费多少、余额还够吗、和前一天比变化多少”等问题。

    Args:
        days: 返回最近多少天的逐日用电，1-90，默认 7。
        date: 基准日 YYYY-MM-DD；缺省=历史重跑的 as-of 目标日，否则=今天。

    Returns:
        成功: {ok, as_of, latest: [...], month_to_date, balance: [...],
              monthly: [...], payments: [...], daily_history: [...]}
        失败: {"error": "data_unavailable", "message": "..."}
    """
    day = (date or "").strip() or as_of_day() or datetime.now(tz=_TZ).date().isoformat()
    cfg = Config.default()
    days = max(1, min(int(days), 90))
    try:
        facts = sgcc.fetch_day_facts(day, cfg)
        hist = sgcc.fetch_history(day, cfg, days=days)
    except sgcc.DataUnavailable as exc:
        return {"error": "data_unavailable", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return {"error": "query_failed", "message": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "as_of": day,
        "latest": facts["daily"],
        "month_to_date": [
            {"household_key": d["household_key"], "date": d["date"], "month_to_date": d["month_to_date"]}
            for d in facts["daily"]
        ],
        "balance": facts["balance"],
        "monthly": facts["monthly"],
        "payments": facts["payments"],
        "daily_history": hist["rows"],
    }
