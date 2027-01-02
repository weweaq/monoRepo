import dataclasses
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_fake_botpy = sys.modules.get("botpy")
if _fake_botpy is None:
    _fake_botpy = types.ModuleType("botpy")
    _fake_botpy.Intents = type("Intents", (), {"__init__": lambda self, **kw: self.__dict__.update(kw)})
    _fake_message = types.ModuleType("botpy.message")
    _fake_message.C2CMessage = type("C2CMessage", (), {})
    _fake_message.GroupMessage = type("GroupMessage", (), {})
    sys.modules["botpy"] = _fake_botpy
    sys.modules["botpy.message"] = _fake_message

from gacore import context as context_mod  # noqa: E402
from gacore import family_group as fg  # noqa: E402
from gacore.frontends.qq import QQApp  # noqa: E402
from gacore.state import new_state  # noqa: E402


def _settings(**overrides):
    base = fg.FamilyGroupSettings(
        enabled=True,
        aliases=("韩立", "老韩"),
        buffer_max=20,
        buffer_ttl_s=1800.0,
        recent_for_gate=10,
        recent_for_context=12,
        debounce_s=0.0,
        active_window_s=600.0,
        discussion_window_s=180.0,
        cooldown_s=90.0,
        hourly_limit=8,
        daily_limit=20,
        gate_enabled=True,
        gate_timeout_s=0.1,
    )
    return dataclasses.replace(base, **overrides)


def _msg(mid, group="group-fam", content="hi", speaker="member-a", images=None):
    msg = SimpleNamespace(
        id=mid,
        group_openid=group,
        content=content,
        attachments=[SimpleNamespace(url=u) for u in (images or [])],
    )
    msg.author = SimpleNamespace(member_openid=speaker, id=speaker)
    return msg


# ------------------------------------------------------------------ rules


def test_is_bot_addressed_detects_alias_anywhere() -> None:
    s = _settings()
    assert fg.is_bot_addressed("韩立 你觉得呢", s.aliases) is True
    assert fg.is_bot_addressed("问一下 老韩", s.aliases) is True
    assert fg.is_bot_addressed("今天天气不错", s.aliases) is False


def test_parse_gate_action_handles_json_and_plain_and_bad(): 
    assert fg.parse_gate_action('{"action":"SPEAK","reason":"自然接话"}') == (True, "自然接话")
    assert fg.parse_gate_action('```json\n{"action":"SILENT","reason":"他们在私聊"}\n```') == (
        False,
        "他们在私聊",
    )
    assert fg.parse_gate_action("SILENT")[0] is False
    assert fg.parse_gate_action("我乱说一个答案") == (False, "parse_failed")
    assert fg.parse_gate_action("") == (False, "empty")


def test_buffer_dedupes_prunes_and_formats_context() -> None:
    now = [1000.0]
    manager = fg.FamilyGroupManager(_settings(buffer_max=3, buffer_ttl_s=100), clock=lambda: now[0])
    manager.record_human("g", msg_id="m1", speaker_id="aaaa", text="你好")
    manager.record_human("g", msg_id="m1", speaker_id="aaaa", text="你好", mentioned_bot=True)
    assert len(manager.recent("g")) == 1
    assert manager.recent("g")[0].mentioned_bot is True

    manager.record_human("g", msg_id="m2", speaker_id="bbbb", text="在吗")
    manager.record_human("g", msg_id="m3", speaker_id="aaaa", text="在")
    manager.record_human("g", msg_id="m4", speaker_id="bbbb", text="好")
    recent = manager.recent("g")
    assert len(recent) == 3
    assert [r.msg_id for r in recent] == ["m2", "m3", "m4"]

    now[0] += 101
    assert manager.recent("g") == []


def test_candidate_requires_active_discussion_or_question() -> None:
    now = [2000.0]
    manager = fg.FamilyGroupManager(_settings(), clock=lambda: now[0])
    r1 = manager.record_human("g", msg_id="1", speaker_id="a", text="今天吃什么")
    # a clear question from one person is enough to enter the gate
    assert manager.is_interjection_candidate("g", r1) is True

    r_plain = manager.record_human("g", msg_id="2", speaker_id="a", text="随便说说")
    assert manager.is_interjection_candidate("g", r_plain) is False
    # two distinct speakers within discussion window -> candidate
    manager.record_human("g", msg_id="3", speaker_id="b", text="我觉得可以")
    r3 = manager.recent("g")[-1]
    assert manager.is_interjection_candidate("g", r3) is True


def test_image_only_message_is_not_gate_candidate() -> None:
    manager = fg.FamilyGroupManager(_settings(), clock=lambda: 2000.0)
    rec = manager.record_human(
        "g", msg_id="img", speaker_id="a", text="[图片]", has_image=True, is_image_only=True
    )
    assert manager.is_interjection_candidate("g", rec) is False


def test_look_at_image_followup_is_candidate() -> None:
    manager = fg.FamilyGroupManager(_settings(), clock=lambda: 2000.0)
    rec = manager.record_human("g", msg_id="m1", speaker_id="a", text="看看我发的图")
    assert manager.is_interjection_candidate("g", rec) is True


def test_detect_social_control_mute_unmute_and_scope() -> None:
    aliases = ("韩立", "老韩")
    assert fg.detect_social_control("韩立先安静会儿", aliases) == "mute"
    assert fg.detect_social_control("老韩别说话", aliases) == "mute"
    assert fg.detect_social_control("安静点", aliases, addressed=True) == "mute"
    assert fg.detect_social_control("韩立可以说话了", aliases) == "unmute"
    assert fg.detect_social_control("不用安静了", aliases, addressed=True) == "unmute"
    # Human-to-human chat without addressing 韩立 must not be intercepted.
    assert fg.detect_social_control("安静点儿，宝宝在睡觉", aliases) is None


def test_muted_blocks_gate_candidate_and_caps() -> None:
    now = [4000.0]
    manager = fg.FamilyGroupManager(_settings(mute_seconds=30), clock=lambda: now[0])
    rec = manager.record_human("g", msg_id="m1", speaker_id="a", text="今晚吃什么？")
    assert manager.is_interjection_candidate("g", rec) is True
    manager.mute("g")
    assert manager.is_muted("g") is True
    assert manager.is_interjection_candidate("g", rec) is False
    assert manager.can_interject("g") == (False, "muted")
    now[0] += 31
    assert manager.is_muted("g") is False
    assert manager.can_interject("g")[0] is True


def test_reply_to_bot_tracks_provider_message_ids() -> None:
    manager = fg.FamilyGroupManager(_settings())
    manager.record_bot("g", "我在", message_ids=["bot-1", "bot-2"])
    assert manager.is_reply_to_bot("g", "bot-2") is True
    assert manager.is_reply_to_bot("g", "human-1") is False
    assert manager.is_reply_to_bot("g", None) is False


def test_cooldown_and_hourly_daily_caps() -> None:
    now = [3000.0]
    settings = _settings(cooldown_s=90, hourly_limit=2, daily_limit=3)
    manager = fg.FamilyGroupManager(settings, clock=lambda: now[0])
    manager.record_bot("g", "我先说一句")
    assert manager.can_interject("g") == (False, "cooldown")
    now[0] += 91
    assert manager.can_interject("g")[0] is True
    manager.record_interjection("g")
    manager.record_interjection("g")
    assert manager.can_interject("g") == (False, "hourly_limit")
    now[0] += 3601
    assert manager.can_interject("g")[0] is True
    manager.record_interjection("g")
    assert manager.can_interject("g") == (False, "daily_limit")


def test_gate_llm_env_uses_opencode_low_and_no_request_log(monkeypatch) -> None:
    captured = {}

    def fake_get_llm(tools, env=None, **kwargs):
        captured["tools"] = tools
        captured["env"] = env
        captured["kwargs"] = kwargs
        return object()

    import gacore.llm as llm_mod

    monkeypatch.setattr(llm_mod, "get_llm", fake_get_llm)
    settings = _settings(
        gate_provider="opencode",
        gate_opencode_model="glm-5.3-flash-free",
        gate_opencode_variant="low",
        gate_timeout_s=15,
    )
    manager = fg.FamilyGroupManager(settings)
    assert manager._get_gate_llm() is not None
    assert captured["tools"] == []
    assert captured["env"]["LLM_PROVIDER"] == "opencode"
    assert captured["env"]["OPENCODE_MODEL"] == "glm-5.3-flash-free"
    assert captured["env"]["OPENCODE_VARIANT"] == "low"
    assert captured["kwargs"]["bind_tools"] is False
    assert captured["kwargs"]["timeout"] == 15
    assert captured["kwargs"]["max_retries"] == 0
    assert captured["kwargs"]["log_requests"] is False


@pytest.mark.asyncio
async def test_gate_speak_and_failure_circuit_breaker() -> None:
    class _FakeLLM:
        def __init__(self, replies):
            self.replies = replies

        def invoke(self, messages):
            if isinstance(self.replies, Exception):
                raise self.replies
            return AIMessage(content=self.replies)

    settings = _settings(gate_breaker_failures=2, gate_breaker_s=300)
    manager = fg.FamilyGroupManager(settings, gate_llm_factory=lambda: _FakeLLM('{"action":"SPEAK","reason":"有观点"}'))
    rec = manager.record_human("g", msg_id="1", speaker_id="a", text="要不要买这个？")
    speak, reason = await manager.evaluate_gate("g", rec)
    assert speak is True and reason == "有观点"

    now = [1000.0]
    failing = fg.FamilyGroupManager(
        settings, gate_llm_factory=lambda: _FakeLLM(RuntimeError("down")), clock=lambda: now[0]
    )
    rec2 = failing.record_human("g", msg_id="2", speaker_id="a", text="在吗？")
    assert await failing.evaluate_gate("g", rec2) == (False, "error")
    assert await failing.evaluate_gate("g", rec2) == (False, "error")
    # circuit is now open: no further LLM call / error
    assert await failing.evaluate_gate("g", rec2) == (False, "circuit_open")


@pytest.mark.asyncio
async def test_family_context_injected_into_dynamic_prompt(tmp_cfg, monkeypatch) -> None:
    monkeypatch.setattr(context_mod, "load_recent_daily_summaries", lambda *a, **k: "")
    monkeypatch.setattr(context_mod, "_rag_recall_block", lambda state: "")
    monkeypatch.setattr(context_mod.fact_card, "build", lambda *a, **k: {})
    monkeypatch.setattr(context_mod.fact_card, "render_compact", lambda *a, **k: "")
    state = new_state("现在几点", tmp_cfg, family_context="[10:00] 成员aaaa：今晚吃什么")
    prompt = context_mod.build_dynamic_context(state, tmp_cfg)
    assert context_mod.FAMILY_GROUP_HEADER in prompt
    assert "今晚吃什么" in prompt
    assert state["family_context"] == "[10:00] 成员aaaa：今晚吃什么"


# ------------------------------------------------------------------ qq wiring


@pytest.mark.asyncio
async def test_shadow_family_message_runs_gate_and_speaks(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app._family_group.settings = _settings(debounce_s=0.0, cooldown_s=0.0)
    app._family_group.evaluate_gate = AsyncMock(return_value=(True, "有观点"))
    app.on_message = AsyncMock()

    # first human message alone (not a question) is not a candidate
    await app._handle_family_group_shadow(_msg("m1", content="今天好累"))
    assert not app._family_gate_tasks
    # partner replies -> active discussion -> candidate -> gate task runs
    await app._handle_family_group_shadow(_msg("m2", content="那早点休息", speaker="member-b"))
    task = app._family_gate_tasks.get("group-fam")
    assert task is not None
    await task
    app._family_group.evaluate_gate.assert_awaited_once()
    app.on_message.assert_awaited_once()
    assert app._family_group._interject_times.get("group-fam")


@pytest.mark.asyncio
async def test_shadow_alias_directly_replies_without_gate(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app._family_group.settings = _settings(debounce_s=0.0)
    app._family_group.evaluate_gate = AsyncMock()
    app.on_message = AsyncMock()

    await app._handle_family_group_shadow(_msg("m1", content="韩立你觉得呢？"))
    app.on_message.assert_awaited_once()
    app._family_group.evaluate_gate.assert_not_awaited()


@pytest.mark.asyncio
async def test_shadow_mute_and_unmute_commands_bypass_agent(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app._family_group.settings = _settings(debounce_s=0.0, mute_seconds=30)
    app.on_message = AsyncMock()
    app.send_text = AsyncMock()

    await app._handle_family_group_shadow(_msg("m1", content="韩立先安静会儿"))
    assert app._family_group.is_muted("group-fam") is True
    app.send_text.assert_awaited_once()
    assert "安静" in app.send_text.await_args.args[1]
    app.on_message.assert_not_awaited()

    await app._handle_family_group_shadow(_msg("m2", content="韩立可以说话了"))
    assert app._family_group.is_muted("group-fam") is False
    assert app.send_text.await_count == 2
    app.on_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_reply_to_bot_message_bypasses_gate(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app._family_group.settings = _settings(debounce_s=0.0)
    app._family_group.evaluate_gate = AsyncMock()
    app.on_message = AsyncMock()
    app._family_group.record_bot("group-fam", "刚才那句", message_ids=["bot-msg-1"])

    msg = _msg("m1", content="那你觉得呢")
    msg.message_reference = SimpleNamespace(message_id="bot-msg-1")
    await app._handle_family_group_shadow(msg)
    app.on_message.assert_awaited_once()
    app._family_group.evaluate_gate.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_family_group_is_ignored_by_family_handler(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app.on_message = AsyncMock()
    await app._handle_family_group_shadow(_msg("m1", group="other-group", content="韩立"))
    app.on_message.assert_not_awaited()
    assert app._family_group.recent("other-group") == []


@pytest.mark.asyncio
async def test_run_agent_injects_prior_family_context_excluding_current(monkeypatch) -> None:
    monkeypatch.setenv("FAMILY_GROUP_OPENIDS", "group-fam")
    app = QQApp(MagicMock())
    app._family_group.settings = _settings(recent_for_context=12)
    app._family_group.record_human("group-fam", msg_id="old", speaker_id="member-a", text="晚上吃火锅")
    app._family_group.record_human("group-fam", msg_id="cur", speaker_id="member-b", text="好啊")
    app._stream_agent = AsyncMock()
    monkeypatch.setattr(app, "_thread_for", lambda _: "thread-fam")
    monkeypatch.setattr("gacore.frontends.qq.actor_id_for", lambda *a, **k: None)

    await app._run_agent("group-fam", "好啊", "member-b", msg_id="cur", is_group=True)
    state = app._stream_agent.await_args.args[1]
    assert "晚上吃火锅" in (state.get("family_context") or "")
    assert "cur" not in [r.msg_id for r in app._family_group.recent("group-fam", exclude_msg_id="cur")]
