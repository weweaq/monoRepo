from __future__ import annotations

import pytest
from family_board.domain import due_info, expiry_info, fridge_summary

TODAY = "2026-12-27"


def test_expiry_before_today_is_expired() -> None:
    info = expiry_info("2026-12-25", TODAY)
    assert info == {"state": "expired", "label": "已过期 2 天", "days": -2}


def test_expiry_today() -> None:
    assert expiry_info(TODAY, TODAY) == {"state": "today", "label": "今天到期", "days": 0}


def test_expiry_soon_boundary_three_days() -> None:
    info = expiry_info("2026-12-30", TODAY)
    assert info == {"state": "soon", "label": "还有 3 天", "days": 3}


def test_expiry_four_days_is_ok() -> None:
    info = expiry_info("2026-12-31", TODAY)
    assert info == {"state": "ok", "label": "还有 4 天", "days": 4}


def test_expiry_none_is_no_date() -> None:
    assert expiry_info(None, TODAY) == {"state": "none", "label": "无日期", "days": None}
    assert expiry_info("", TODAY) == {"state": "none", "label": "无日期", "days": None}


@pytest.mark.parametrize("bad", ["2026-13-40", "2026/12/27", "2026-1-1", "tomorrow"])
def test_expiry_rejects_invalid_date(bad: str) -> None:
    with pytest.raises(ValueError):
        expiry_info(bad, TODAY)


def test_fridge_summary_counts_and_excludes_today_from_soon() -> None:
    items = [
        {"kind": "fridge", "expires_on": "2026-12-25"},
        {"kind": "fridge", "expires_on": "2026-12-26"},
        {"kind": "fridge", "expires_on": TODAY},
        {"kind": "fridge", "expires_on": "2026-12-28"},
        {"kind": "fridge", "expires_on": "2026-12-30"},
        {"kind": "fridge", "expires_on": "2027-01-10"},
        {"kind": "fridge", "expires_on": None},
        {"kind": "task", "expires_on": TODAY},
    ]
    summary = fridge_summary(items, TODAY)
    assert summary == {"expired": 2, "today": 1, "soon": 2, "total": 7}


def test_due_info_states() -> None:
    assert due_info(None, TODAY) == {"state": "none", "label": "", "days": None}
    assert due_info("2026-12-25", TODAY) == {"state": "overdue", "label": "已逾期 2 天", "days": -2}
    assert due_info(TODAY, TODAY) == {"state": "today", "label": "今天截止", "days": 0}
    assert due_info("2026-12-30", TODAY) == {"state": "upcoming", "label": "还有 3 天", "days": 3}
