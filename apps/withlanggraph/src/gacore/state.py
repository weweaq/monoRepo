"""LangGraph state schema and initializer for gacore.

The state schema extends the official ``langchain.agents.middleware.AgentState`` (which
provides the ``messages`` channel with the add_messages reducer plus the ``jump_to``
temporary control channel used by create_agent middleware) with gacore's overwrite-only
working channels. Every custom channel has no reducer, so LangGraph's default overwrite
semantics apply: the latest update replaces the previous value.
"""

from __future__ import annotations

from typing import Any, Final, TypedDict

from langchain.agents.middleware import AgentState
from langchain_core.messages import HumanMessage

from gacore.config import Config


class CompanionTurnContext(TypedDict):
    """Companion identity for the current turn: which actor is speaking, to whom."""

    actor_id: str
    principal_id: str


EXIT_REASONS: Final = (
    "CURRENT_TASK_DONE",
    "EXITED",
    "MAX_TURNS_EXCEEDED",
    "AGENT_ERROR",
    "TIME_GUARD_EXCEEDED",
)
DEFAULT_MAX_TURNS: Final = 40


class GAState(AgentState[Any], total=False):
    """Agent loop state: official AgentState channels plus gacore's working channels.

    Inherited from ``AgentState``: ``messages`` (add_messages reducer) and ``jump_to``
    (ephemeral control channel consumed by create_agent's routing edges). The remaining
    channels are gacore-specific and use plain overwrite semantics.
    """

    working: dict
    current_turn: int
    max_turns: int
    done_hooks: list[str]
    retry_count: int
    time_guard_retries: int  # output-side time-guard retry budget (see middleware.py)
    exit_reason: str | None
    pending_images: list[str]  # accumulated image paths for multi-image processing
    active_card: str | None  # active character-card id for this conversation; declared so the graph channel does not drop it
    rollover_context: str | None  # one-shot cross-day memory injection (from onboard_pack.json); cleared after first turn
    context_summary: str | None  # deterministic compacted summary of older user turns
    context_compacted_through: int | None  # index into messages: messages before this are folded into context_summary
    output_mode: str | None  # per-turn output formatting mode ("proposal" = multi-option reply); cleared by cleanup_images after the turn
    target_day: str | None  # scheduled/rerun: historical target day for fact-card time-slicing; None = real-time today
    companion_context: CompanionTurnContext | None  # owner C2C only; enables the Self memory block
    memory_scope: str  # "owner" (default) or "guest": guests skip legacy long-term memory writes
    fast_reply: bool  # cheap turn for casual one-liners: skip RAG recall, tools stay bound
    family_context: str | None  # recent family-group transcript injected only for family group turns


def new_state(
    user_input: str | list[dict[str, Any]],
    cfg: Config,
    active_card: str | None = None,
    target_day: str | None = None,
    companion_context: CompanionTurnContext | None = None,
    fast_reply: bool = False,
    memory_scope: str = "owner",
    family_context: str | None = None,
) -> GAState:
    """Seed a fresh GAState for a new conversation with the user's first message.

    target_day: historical day (YYYY-MM-DD) for scheduled/rerun runs so the per-turn
    context time-slices langTrack facts to that day; None = real-time today.

    companion_context: set only for owner C2C turns so the system prompt can inject
    that actor's verified self-memory; group chats and non-owners keep it None.

    fast_reply: casual one-liner turn — same graph/tools/prompt/delivery path as every
    other turn, only the vector-recall step is skipped (see qq.py).

    memory_scope: ``"owner"`` (default) keeps the legacy long-term-memory path; ``"guest"``
    marks a group-chat or non-owner turn so ``memory_maintain`` never writes user memory.
    """
    return GAState(
        messages=[HumanMessage(content=user_input)],
        working={},
        current_turn=0,
        max_turns=cfg.max_turns,
        done_hooks=[],
        retry_count=0,
        time_guard_retries=0,
        exit_reason=None,
        active_card=active_card,
        target_day=target_day,
        companion_context=companion_context,
        memory_scope=memory_scope,
        fast_reply=fast_reply,
        family_context=family_context,
        pending_images=[],
        context_summary="",
        context_compacted_through=0,
    )
