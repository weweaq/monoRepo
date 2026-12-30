"""网上国网电费数据只读适配（数据由 sgcc-power 增量写入 history.db）。

本模块绝不写 sgcc-power 的数据库，只读查询；持久化与增量去重由 sgcc-power 负责。
"""

from __future__ import annotations

import datetime as _dt
import sqlite3
from pathlib import Path
from typing import Any

from gacore.config import Config


class DataUnavailable(Exception):
    """本地数据文件缺失或不可读。"""


def db_path(cfg: Config) -> Path:
    return cfg.sgcc_db_path or (cfg.root / "data" / "sgcc_history.db")


def _connect_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise DataUnavailable(f"未找到电费本地库：{path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _shift_day(date: str, delta: int) -> str:
    d = _dt.date.fromisoformat(date[:10]) + _dt.timedelta(days=delta)
    return d.isoformat()


def _month_bounds(date: str) -> tuple[str, str]:
    d = _dt.date.fromisoformat(date[:10])
    start = d.replace(day=1).isoformat()
    return start, d.isoformat()


def fetch_day_facts(date: str, cfg: Config) -> dict[str, Any]:
    """读取截至 date（含）的电费事实；不读取未来数据，支持历史日报回填。"""
    path = db_path(cfg)
    conn = _connect_ro(path)
    try:
        households = [
            dict(r)
            for r in conn.execute(
                "SELECT household_key, account_name, cons_name, cons_no_tail FROM households ORDER BY household_key"
            ).fetchall()
        ]
        if not households:
            return {"as_of": date, "households": [], "daily": [], "monthly": [], "balance": [], "payments": []}

        daily: list[dict[str, Any]] = []
        monthly: list[dict[str, Any]] = []
        balance: list[dict[str, Any]] = []
        payments: list[dict[str, Any]] = []
        today = _dt.date.today().isoformat()
        month_start, _ = _month_bounds(date)

        for hh in households:
            hk = hh["household_key"]
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT date, total, valley, flat, peak, tip, updated_at
                    FROM daily_usage WHERE household_key=? AND date<=?
                    ORDER BY date DESC LIMIT 31
                    """,
                    (hk, date),
                ).fetchall()
            ]
            if rows:
                latest = rows[0]
                fallback = False
                # 当天（未结算）total=0 时，若存在更早的非零值，展示最近有效日并标明实际日期
                if date == today and latest["date"] == date and float(latest["total"] or 0) <= 0:
                    for cand in rows[1:]:
                        if float(cand["total"] or 0) > 0:
                            latest = cand
                            fallback = True
                            break
                prev = None
                for cand in rows:
                    if cand["date"] < latest["date"] and float(cand["total"] or 0) > 0:
                        prev = cand
                        break
                prev_total = float(prev["total"]) if prev is not None else None
                total = float(latest["total"] or 0)
                delta = round(total - prev_total, 2) if prev_total is not None else None
                pct = (
                    round((total - prev_total) / prev_total * 100, 1)
                    if prev_total not in (None, 0)
                    else None
                )
                month_rows = [
                    r for r in rows if month_start <= r["date"] <= date
                ]
                month_sum = round(sum(float(r["total"] or 0) for r in month_rows), 2)
                daily.append(
                    {
                        "household_key": hk,
                        "account_name": hh["account_name"],
                        "cons_name": hh["cons_name"],
                        "cons_no_tail": hh["cons_no_tail"],
                        "date": latest["date"],
                        "target_date": date,
                        "fallback": fallback,
                        "total": round(total, 2),
                        "valley": round(float(latest["valley"] or 0), 2),
                        "flat": round(float(latest["flat"] or 0), 2),
                        "peak": round(float(latest["peak"] or 0), 2),
                        "tip": round(float(latest["tip"] or 0), 2),
                        "prev_date": prev["date"] if prev else None,
                        "prev_total": round(prev_total, 2) if prev_total is not None else None,
                        "delta": delta,
                        "delta_pct": pct,
                        "month_to_date": month_sum,
                        "updated_at": latest.get("updated_at"),
                    }
                )

            bills = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT ym, fee, pq, avg_price, updated_at
                    FROM monthly_bills WHERE household_key=? AND ym<=?
                    ORDER BY ym DESC LIMIT 6
                    """,
                    (hk, date[:7]),
                ).fetchall()
            ]
            for bill in bills:
                bill["account_name"] = hh["account_name"]
                bill["cons_no_tail"] = hh["cons_no_tail"]
                monthly.append(bill)

            bal = conn.execute(
                """
                SELECT recorded_date, recorded_at, balance, prepay_bal, payable,
                       settled_amt, month_pq, esti_amt, balance_mode
                FROM balance_snapshots WHERE household_key=? AND recorded_date<=?
                ORDER BY recorded_at DESC LIMIT 1
                """,
                (hk, date),
            ).fetchone()
            if bal is not None:
                b = dict(bal)
                b["account_name"] = hh["account_name"]
                b["cons_no_tail"] = hh["cons_no_tail"]
                balance.append(b)

            for pay in conn.execute(
                """
                SELECT pay_date, amount, mode, type_name
                FROM payment_records WHERE household_key=? AND pay_date<=?
                ORDER BY pay_date DESC, first_seen_at DESC LIMIT 10
                """,
                (hk, date),
            ).fetchall():
                p = dict(pay)
                p["account_name"] = hh["account_name"]
                p["cons_no_tail"] = hh["cons_no_tail"]
                payments.append(p)

        return {
            "as_of": date,
            "households": households,
            "daily": daily,
            "monthly": monthly,
            "balance": balance,
            "payments": payments,
        }
    finally:
        conn.close()


def fetch_history(date: str, cfg: Config, days: int = 30) -> dict[str, Any]:
    """读取截至 date 的近 N 天逐日用电（供 detail / 聊天工具使用）。"""
    path = db_path(cfg)
    conn = _connect_ro(path)
    try:
        start = _shift_day(date, -(max(1, days) - 1))
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.household_key, h.account_name, h.cons_no_tail,
                       d.date, d.total, d.valley, d.flat, d.peak, d.tip
                FROM daily_usage d JOIN households h ON h.household_key=d.household_key
                WHERE d.date BETWEEN ? AND ? ORDER BY d.date DESC, d.household_key
                """,
                (start, date),
            ).fetchall()
        ]
        return {"start": start, "end": date, "rows": rows}
    finally:
        conn.close()
