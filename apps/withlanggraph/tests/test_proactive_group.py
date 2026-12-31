"""Tests for proactive QQ group outreach (target=group)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gacore import proactive
from gacore.config import Config
from gacore.scheduler import Job

_TZ = timezone(timedelta(hours=8))
_GROUP_NUMBER = "691127986"
_GROUP_OPENID = "GROUP_OPENID_A"


def _dt(y: int, mo: int, d: int, h: int = 0, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=_TZ)


def _write_group_config(tmp_path: Path) -> Config:
    cfg = Config.for_tests(tmp_path)
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "proactive.json").write_text(
        json.dumps(
            {
                "target": {"channel": "c2c", "users": [], "groups": [_GROUP_NUMBER]},
                "guard": {"max_per_day": 2, "min_gap_hours": 3},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return cfg


@pytest.fixture
def fake_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    import gacore.langTrack.qq_push as qq_push_mod

    monkeypatch.setattr(
        qq_push_mod,
        "load_known_groups",
        lambda: {
            _GROUP_NUMBER: {
                "group_openid": _GROUP_OPENID,
                "alias": "尚婧、韩立、shen & du",
            }
        },
    )


def test_target_groups_resolves_number_and_alias(
    tmp_path: Path, fake_groups: None
) -> None:
    cfg = _write_group_config(tmp_path)
    groups = proactive._target_groups(cfg)
    assert groups == [
        {
            "number": _GROUP_NUMBER,
            "group_openid": _GROUP_OPENID,
            "alias": "尚婧、韩立、shen & du",
        }
    ]


def test_target_groups_missing_config_is_empty(tmp_path: Path, fake_groups: None) -> None:
    cfg = Config.for_tests(tmp_path)
    assert proactive._target_groups(cfg) == []


def test_build_group_prompt_includes_group_and_privacy_boundary() -> None:
    job = Job(
        name="group-chat",
        schedule="every 2h",
        prompt="结合最近群聊随口搭话",
        type="proactive",
        target="group",
        scene="group",
    )
    group = {
        "number": _GROUP_NUMBER,
        "group_openid": _GROUP_OPENID,
        "alias": "测试群",
    }
    prompt = proactive.build_group_proactive_prompt(
        job,
        group,
        _dt(2026, 12, 31, 10, 0),
        recent_messages=[
            {"ts": "2026-12-31T09:59:00+08:00", "speaker": "群成员", "text": "今天好冷"}
        ],
        actor_name="韩立",
    )
    assert "韩立" in prompt
    assert _GROUP_OPENID in prompt
    assert "今天好冷" in prompt
    assert "不得透露只在私聊里说过的隐私" in prompt
    assert f'group="{_GROUP_OPENID}"' in prompt


def test_group_job_sends_once_and_marks_group_state(
    tmp_path: Path, fake_groups: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_group_config(tmp_path)
    cfg.memory_dir.mkdir(parents=True, exist_ok=True)
    (cfg.memory_dir / "qq_chat_log.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-12-31T09:59:00+08:00",
                "chat_id": _GROUP_OPENID,
                "user_id": "MEMBER_1",
                "direction": "user",
                "text": "今天好冷",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    captured: dict = {}

    def fake_headless(
        job,
        cfg_,
        prompt,
        max_turns,
        active_card=None,
        owner_openid="",
        group_openid="",
    ):
        captured.update(
            {
                "group_openid": group_openid,
                "owner_openid": owner_openid,
                "prompt": prompt,
            }
        )
        return (
            "CURRENT_TASK_DONE",
            "",
            [
                json.dumps(
                    {
                        "status": "sent",
                        "ok": 1,
                        "to": [_GROUP_OPENID],
                        "failures": [],
                        "ids": {_GROUP_OPENID: "m-group-1"},
                        "actual_message": "天冷，诸位道友记得添衣。",
                    },
                    ensure_ascii=False,
                )
            ],
        )

    monkeypatch.setattr(proactive, "_headless_run", fake_headless)
    job = Job(
        name="group-chat",
        schedule="every 2h",
        prompt="结合最近群聊随口搭话",
        type="proactive",
        target="group",
        scene="group",
        max_turns=8,
    )
    result = proactive.run_proactive_job(job, cfg=cfg, clock=lambda: _dt(2026, 12, 31, 10, 0))
    assert result["attempted"] == 1
    assert result["sent"] == 1
    assert captured["group_openid"] == _GROUP_OPENID
    assert captured["owner_openid"] == ""
    assert "今天好冷" in captured["prompt"]

    state = proactive.load_state(cfg)
    entry = state[f"g_{_GROUP_OPENID}"]
    assert entry["daily_count"] == 1
    assert entry["last_sent_date"] == "2026-12-31"
    assert entry["last_sent"]["group"]

    rows = [
        json.loads(line)
        for line in (cfg.memory_dir / "qq_chat_log.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert rows[-1]["chat_id"] == _GROUP_OPENID
    assert rows[-1]["direction"] == "bot"
    assert rows[-1]["text"] == "天冷，诸位道友记得添衣。"


def test_group_job_without_target_groups_skips(
    tmp_path: Path, fake_groups: None
) -> None:
    cfg = Config.for_tests(tmp_path)
    job = Job(
        name="group-chat",
        schedule="every 2h",
        prompt="群里说一句",
        type="proactive",
        target="group",
        scene="group",
    )
    result = proactive.run_proactive_job(job, cfg=cfg, clock=lambda: _dt(2026, 12, 31, 10, 0))
    assert result["sent"] == 0
    assert result["skipped"] == [{"group": "", "reason": "no_target_groups"}]
