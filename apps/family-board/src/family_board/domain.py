"""Pure domain helpers: shelf-life urgency and due-date info (no I/O)."""

from __future__ import annotations

import re
from datetime import date

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_iso_date(value: str, *, field: str = "日期") -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise ValueError(f"{field}必须是 YYYY-MM-DD 格式")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field}不是有效日期") from exc


def _diff_days(target: str, today: str) -> int:
    return (parse_iso_date(target, field="目标日期") - parse_iso_date(today, field="今天日期")).days


def expiry_info(expires_on: str | None, today: str) -> dict:
    """Classify a fridge item's expiry relative to `today` (both YYYY-MM-DD strings).

    Returns {"state", "label", "days"}; state is one of expired / today / soon / ok / none.
    """
    if expires_on is None or expires_on == "":
        return {"state": "none", "label": "无日期", "days": None}
    days = _diff_days(expires_on, today)
    if days < 0:
        return {"state": "expired", "label": f"已过期 {-days} 天", "days": days}
    if days == 0:
        return {"state": "today", "label": "今天到期", "days": 0}
    if days <= 3:
        return {"state": "soon", "label": f"还有 {days} 天", "days": days}
    return {"state": "ok", "label": f"还有 {days} 天", "days": days}


def fridge_summary(items: list[dict], today: str) -> dict:
    """Count fridge urgency buckets; `soon` excludes today (matches card labels)."""
    expired = today_count = soon = total = 0
    for item in items:
        if item.get("kind") != "fridge":
            continue
        total += 1
        state = expiry_info(item.get("expires_on"), today)["state"]
        if state == "expired":
            expired += 1
        elif state == "today":
            today_count += 1
        elif state == "soon":
            soon += 1
    return {"expired": expired, "today": today_count, "soon": soon, "total": total}


def due_info(due_date: str | None, today: str) -> dict:
    """Classify a task's due date relative to `today`."""
    if due_date is None or due_date == "":
        return {"state": "none", "label": "", "days": None}
    days = _diff_days(due_date, today)
    if days < 0:
        return {"state": "overdue", "label": f"已逾期 {-days} 天", "days": days}
    if days == 0:
        return {"state": "today", "label": "今天截止", "days": 0}
    return {"state": "upcoming", "label": f"还有 {days} 天", "days": days}
