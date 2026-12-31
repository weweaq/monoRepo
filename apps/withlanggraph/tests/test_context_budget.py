"""Tests for token-watermark compaction, stable prefix, and tool output budget."""

from __future__ import annotations

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from gacore import middleware as mw
from gacore.config import Config
from gacore.context import (
    CONTEXT_SUMMARY_HEADER,
    _ANTI_LOOP_HINT,
    compact_history_summary,
    periodic_hints,
    trim_messages,
)
from gacore.frontends import qq
from gacore.middleware import (
    ContextCompactionMiddleware,
    GAPromptMiddleware,
    ToolOutputBudgetMiddleware,
)
from gacore.state import new_state


def _state(messages: list[object], cfg: Config) -> dict:
    state = new_state("hello", cfg)
    state["messages"] = messages
    return state


def _rounds(n: int, text: str = "q") -> list[object]:
    out: list[object] = []
    for i in range(n):
        out.append(HumanMessage(content=f"{text}{i}"))
        out.append(AIMessage(content=f"a{i}"))
    return out


def test_trim_messages_keeps_last_six_user_rounds_legacy() -> None:
    """trim_messages stays as a legacy helper; production now uses compaction."""
    trimmed = trim_messages(_rounds(8))
    assert len(trimmed) == 12
    assert isinstance(trimmed[0], HumanMessage)
    assert trimmed[0].content == "q2"
    assert trimmed[-1].content == "a7"


def test_compact_history_summary_is_deterministic_and_skips_tool_payloads() -> None:
    msgs = [
        HumanMessage(content="2026-12-30 查一下电费"),
        AIMessage(content="", tool_calls=[{"name": "electricity_summary", "args": {}, "id": "c1", "type": "tool_call"}]),
        ToolMessage(content="X" * 9000, tool_call_id="c1", name="electricity_summary"),
        AIMessage(content="昨天电费是 32 元"),
    ]
    out = compact_history_summary("", msgs, max_lines=10)
    assert "[用户] 2026-12-30 查一下电费" in out
    assert "[韩立调用工具] electricity_summary" in out
    assert "[韩立] 昨天电费是 32 元" in out
    assert "X" * 100 not in out
    assert "[历史@时间戳]" in out


def test_prompt_is_frozen_within_user_turn_and_rebuilt_on_new_turn(
    tmp_cfg: Config, monkeypatch
) -> None:
    calls: list[str] = []

    def fake_dynamic(state, cfg):
        calls.append("build")
        return "DYN:" + str(state["messages"][-1].content)

    monkeypatch.setattr(mw, "build_dynamic_context", fake_dynamic)
    app = GAPromptMiddleware(tmp_cfg)
    state = _state([HumanMessage(content="first question")], tmp_cfg)

    p1 = app._cached_system_prompt(state)
    p2 = app._cached_system_prompt(state)
    assert p1 == p2 == "DYN:first question"
    assert len(calls) == 1

    # A tool loop appends AI/Tool messages but stays in the same user turn.
    state["messages"] = [
        HumanMessage(content="first question"),
        AIMessage(content="calling tool"),
        ToolMessage(content="result", tool_call_id="t1", name="code_run"),
    ]
    assert app._cached_system_prompt(state) == p1
    assert len(calls) == 1

    state["messages"].append(HumanMessage(content="second question"))
    assert app._cached_system_prompt(state) == "DYN:second question"
    assert len(calls) == 2


def test_inject_prompt_places_static_prefix_summary_and_dynamic_tail(
    tmp_cfg: Config, monkeypatch
) -> None:
    monkeypatch.setattr(mw, "build_static_system_prompt", lambda state, cfg: "STATIC-RULES")
    monkeypatch.setattr(mw, "build_dynamic_context", lambda state, cfg: "DYNAMIC-TAIL")
    app = GAPromptMiddleware(tmp_cfg)
    state = _state(_rounds(4), tmp_cfg)
    state["context_summary"] = "earlier folded context"
    state["context_compacted_through"] = 4  # first 2 rounds compacted

    class _Request:
        def __init__(self, st):
            self.state = st

        def override(self, **kwargs):
            return kwargs

    out = app._inject_prompt(_Request(state))
    assert out["system_message"].content.startswith("STATIC-RULES")
    assert CONTEXT_SUMMARY_HEADER in out["system_message"].content
    assert "earlier folded context" in out["system_message"].content
    visible = out["messages"]
    # 8 msgs - 4 compacted = 4 kept, plus 1 dynamic SystemMessage before last Human.
    assert len(visible) == 5
    assert visible[0].content == "q2"
    assert isinstance(visible[-3], SystemMessage)
    assert visible[-3].content == "DYNAMIC-TAIL"
    assert isinstance(visible[-2], HumanMessage) and visible[-2].content == "q3"
    assert visible[-1].content == "a3"


def test_compaction_triggers_only_over_watermark_and_keeps_recent_rounds(
    tmp_cfg: Config, monkeypatch
) -> None:
    monkeypatch.setenv("CONTEXT_BASE_TOKENS", "0")
    monkeypatch.setenv("CONTEXT_TOKEN_SOFT_LIMIT", "7000")
    monkeypatch.setenv("CONTEXT_KEEP_ROUNDS", "2")
    original = new_state("hello", tmp_cfg)
    messages = []
    for i in range(5):
        messages.append(HumanMessage(content=f"user{i} " + "Y" * 100))
        messages.append(ToolMessage(content="T" * 5000, tool_call_id=f"t{i}", name="code_run"))
        messages.append(AIMessage(content=f"answer{i}"))
    state = dict(original)
    state["messages"] = messages
    mw_comp = ContextCompactionMiddleware(tmp_cfg)

    update = mw_comp.before_model(state, None)  # type: ignore[arg-type]
    assert update is not None
    assert update["context_compacted_through"] == 9  # keep last 2 rounds (user3/4)
    assert "user0" in update["context_summary"]
    assert "user2" in update["context_summary"]
    assert "user3" not in update["context_summary"]

    # Small history under the watermark must not compact or trim.
    small_state = dict(original)
    small_state["messages"] = [HumanMessage(content="hi"), AIMessage(content="hello")]
    assert mw_comp.before_model(small_state, None) is None  # type: ignore[arg-type]


def test_tool_output_budget_truncates_and_saves_artifact(tmp_cfg: Config) -> None:
    budget = ToolOutputBudgetMiddleware(tmp_cfg, max_chars=1200)
    raw = "X" * 5000
    result = budget._cap_result(ToolMessage(content=raw, tool_call_id="call-1", name="code_run"))
    assert isinstance(result, ToolMessage)
    assert len(result.content) <= 1200
    assert "TOOL OUTPUT TRUNCATED" in result.content
    assert "original=5000" in result.content

    artifacts = list((tmp_cfg.logs_dir / "tool_results").rglob("code_run_*.txt"))
    assert artifacts, "full tool output artifact should be saved"
    assert artifacts[0].read_text(encoding="utf-8") == raw

    small = ToolMessage(content="short", tool_call_id="call-2", name="get_time")
    assert budget._cap_result(small) is small


def test_tool_budget_middleware_is_wired_through_create_agent(
    tmp_cfg: Config, message_llm
) -> None:
    from langchain.agents import create_agent
    from langchain_core.tools import tool as lc_tool

    @lc_tool
    def big_tool() -> str:
        """Return a deliberately large payload."""
        return "Z" * 9000

    model = message_llm(
        [
            AIMessage(
                content="",
                tool_calls=[{"name": "big_tool", "args": {}, "id": "call_big", "type": "tool_call"}],
            ),
            AIMessage(content="done"),
        ]
    )
    graph = create_agent(
        model,
        tools=[big_tool],
        middleware=[ToolOutputBudgetMiddleware(tmp_cfg, max_chars=1000)],
    )
    out = graph.invoke(
        {"messages": [HumanMessage(content="run")]},
        {"configurable": {"thread_id": "budget-wire-test"}},
    )
    tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 1
    assert len(tool_msgs[0].content) <= 1000
    assert "TOOL OUTPUT TRUNCATED" in tool_msgs[0].content


def test_compaction_state_update_is_applied_before_model(
    tmp_cfg: Config, monkeypatch, message_llm
) -> None:
    """End to end: before_model compaction update must be visible to the next model call."""
    from langchain.agents import create_agent

    monkeypatch.setenv("CONTEXT_BASE_TOKENS", "0")
    monkeypatch.setenv("CONTEXT_TOKEN_SOFT_LIMIT", "7000")
    monkeypatch.setenv("CONTEXT_KEEP_ROUNDS", "2")
    monkeypatch.setattr(mw, "build_static_system_prompt", lambda state, cfg: "STATIC")
    monkeypatch.setattr(mw, "build_dynamic_context", lambda state, cfg: "DYN")

    graph = create_agent(
        message_llm([AIMessage(content="ok")]),
        tools=[],
        state_schema=mw.GAState,
        middleware=[ContextCompactionMiddleware(tmp_cfg), GAPromptMiddleware(tmp_cfg)],
        checkpointer=None,
    )
    state = new_state("seed", tmp_cfg)
    state["messages"] = []
    for i in range(5):
        state["messages"].append(HumanMessage(content=f"u{i} " + "Y" * 100))
        state["messages"].append(ToolMessage(content="T" * 5000, tool_call_id=f"t{i}", name="code_run"))
        state["messages"].append(AIMessage(content=f"a{i}"))
    out = graph.invoke(dict(state), {"configurable": {"thread_id": "compact-wire"}})
    assert out.get("context_compacted_through") == 9
    summary = str(out.get("context_summary") or "")
    assert "u0" in summary
    assert "u4" not in summary
    assert out["messages"][-1].content == "ok"


def test_anti_loop_hint_fires_before_max_turns(tmp_cfg: Config) -> None:
    state = new_state("hi", tmp_cfg)
    state["max_turns"] = 12
    state["current_turn"] = 11
    hints = periodic_hints(11, tmp_cfg, anti_loop_after=10)
    assert _ANTI_LOOP_HINT in hints


def test_thread_key_is_isolated_between_user_and_group(monkeypatch) -> None:
    monkeypatch.setattr(qq, "_user_threads", {})
    monkeypatch.setattr(qq, "_save_user_threads", lambda: None)
    app = SimpleNamespace()
    user_thread = qq.QQApp._thread_for(app, "user-openid")
    group_thread = qq.QQApp._thread_for(app, "group-openid")
    assert user_thread != group_thread
    assert group_thread == qq.QQApp._thread_for(app, "group-openid")
    assert group_thread.startswith("qq-group-openid-")
