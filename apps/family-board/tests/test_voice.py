from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from family_board import voice
from family_board.domain import due_info, expiry_info
from family_board.voice import (
    MAX_SPEAK_CHARS,
    VoiceError,
    build_voice_summary,
    select_online_device,
    speak_text,
)

TODAY = "2026-12-27"


def _day(offset: int | None) -> str | None:
    if offset is None:
        return None
    return (date.fromisoformat(TODAY) + timedelta(days=offset)).isoformat()


def _item(
    item_id: int,
    kind: str,
    title: str,
    *,
    offset: int | None = None,
    status: str = "todo",
    assignee_id: int | None = None,
) -> dict[str, Any]:
    item = {
        "id": item_id,
        "kind": kind,
        "title": title,
        "status": status,
        "assignee_id": assignee_id,
    }
    if kind == "fridge":
        item["expiry"] = expiry_info(_day(offset), TODAY)
    else:
        item["due"] = due_info(_day(offset), TODAY)
    return item


def _state(*items: dict[str, Any], members: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"today": TODAY, "members": members or [], "items": list(items)}


def test_empty_state_is_speakable() -> None:
    summary = build_voice_summary(_state())
    assert summary.startswith("家庭看板，12月27日。")
    assert "没有待办" in summary
    assert "冰箱里也没有记录" in summary
    assert len(summary) <= MAX_SPEAK_CHARS


def test_summary_prioritises_urgent_items_and_skips_done_and_far_items() -> None:
    members = [{"id": 1, "name": "小明"}]
    state = _state(
        _item(1, "fridge", "过期牛奶", offset=-1),
        _item(2, "fridge", "豆浆", offset=0),
        _item(3, "fridge", "青菜", offset=2),
        _item(4, "fridge", "鸡蛋", offset=10),
        _item(5, "task", "交电费", offset=0, assignee_id=1),
        _item(6, "task", "修水龙头", offset=-2),
        _item(7, "task", "买电池", offset=2, assignee_id=1),
        _item(8, "task", "已完成任务", offset=0, status="done"),
        _item(9, "task", "远期任务", offset=10),
        _item(10, "task", "没日期任务", offset=None),
        members=members,
    )

    summary = build_voice_summary(state)
    assert "冰箱共4样，已过期1样，今天到期1样，1到3天内到期1样。" in summary
    assert "待办共5条，已逾期1条，今天截止1条，1到3天内到期1条。" in summary
    assert "过期牛奶已过期1天" in summary
    assert "豆浆今天到期" in summary
    assert "青菜还有2天到期" in summary
    assert "交电费，小明负责，今天截止" in summary
    assert "修水龙头，全家负责，已逾期2天" in summary
    assert "买电池，小明负责，2天后截止" in summary
    assert "已完成任务" not in summary
    assert "鸡蛋" not in summary
    assert "远期任务" not in summary
    assert "没日期任务" not in summary
    assert len(summary) <= MAX_SPEAK_CHARS


def test_summary_never_exceeds_limit_and_counts_omitted_items() -> None:
    items = [_item(i, "task", f"今天要处理的家务事项{i:02d}", offset=0) for i in range(1, 61)]
    summary = build_voice_summary(_state(*items))
    assert len(summary) <= MAX_SPEAK_CHARS
    assert "今天要处理的家务事项01" in summary
    assert "另有" in summary
    assert "未播报" in summary


def test_no_urgent_items_still_gives_a_summary() -> None:
    state = _state(_item(1, "fridge", "鸡蛋", offset=10), _item(2, "task", "远期任务", offset=10))
    summary = build_voice_summary(state)
    assert "没有紧急事项" in summary
    assert "鸡蛋" not in summary


def test_select_online_device_filters_and_requires_unique_match() -> None:
    online = {"cuid": "c1", "client_id": "id1", "device_name": "管家", "online_status": True}
    offline = {"cuid": "c2", "client_id": "id2", "device_name": "离线机", "online_status": False}
    other = {"cuid": "c3", "client_id": "id3", "device_name": "客厅", "online_status": True}

    assert select_online_device([offline, online]) is online
    with pytest.raises(VoiceError, match="多台在线设备"):
        select_online_device([online, other])
    assert select_online_device([online, other], "客厅") is other
    with pytest.raises(VoiceError, match="没有找到"):
        select_online_device([offline, online], "客厅")


def test_speak_text_uses_authorized_device_and_checks_result(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, list[str]]] = []

    def fake_call(tool: str, args: list[str], *, timeout: int = 60) -> Any:
        calls.append((tool, args))
        if tool == "list_user_devices":
            return {"cuid": "c1", "client_id": "id1", "device_name": "管家", "online_status": True}
        return {"content": [{"type": "text", "text": "文本发送成功: 测试播报"}]}

    monkeypatch.setattr(voice, "_call_mcporter", fake_call)
    result = speak_text("测试播报")
    assert "文本发送成功" in result
    assert calls[0][0] == "list_user_devices"
    assert calls[1] == ("xiaodu_speak", ["text=测试播报", "cuid=c1", "client_id=id1"])


def test_speak_text_rejects_long_text_before_any_call(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(voice, "_call_mcporter", lambda *a, **k: calls.append("called"))
    with pytest.raises(VoiceError, match="500"):
        speak_text("字" * (MAX_SPEAK_CHARS + 1))
    assert calls == []


def test_speak_text_treats_non_success_content_as_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_call(tool: str, args: list[str], *, timeout: int = 60) -> Any:
        if tool == "list_user_devices":
            return {"cuid": "c1", "client_id": "id1", "device_name": "管家", "online_status": True}
        return {"content": [{"type": "text", "text": "文本长度超限，请输入长度500字符以内的文本"}]}

    monkeypatch.setattr(voice, "_call_mcporter", fake_call)
    with pytest.raises(VoiceError, match="播报失败"):
        speak_text("测试")


def test_cli_dry_run_prints_summary(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(voice, "build_state", lambda db: _state())
    assert voice.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "家庭看板" in out
