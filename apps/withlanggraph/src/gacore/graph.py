"""LangGraph agent wiring for gacore: the official create_agent loop and its runner.

Replaces the hand-written 2-node StateGraph with ``langchain.agents.create_agent``: the
official prebuilt agent topology (model node + prebuilt ToolNode + tool routing) with
GA's turn logic carried by middleware (gacore.middleware) and the custom GAState schema.
ask_user interrupts pause the graph via the checkpointer and resume with a Command, as
before.

Image-aware pre-processing: classify_message / wait_for_text nodes wrap the core agent
subgraph to implement multi-image accumulation via LangGraph interrupt/resume. Images
are batched in state.pending_images until the user provides text; then all images +
text are routed to the core agent (process node) for VLM analysis.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final, Iterator

from langchain.agents import create_agent
from langchain.agents.middleware import ModelRetryMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from gacore.config import Config
from gacore.multimodal import content_text
from gacore.jsonl_logger import get_logger
from gacore.llm import get_llm
from gacore.memory_audit import record_audit
from gacore.memory_maintenance import CombinedTrigger, KeywordTrigger, VectorTrigger, build_llm_judge, maintain_once
from gacore.middleware import (
    ContextCompactionMiddleware,
    GAPromptMiddleware,
    GATurnLogicMiddleware,
    ToolOutputBudgetMiddleware,
    format_agent_error,
)
from gacore.state import GAState, new_state
from gacore.tools import build_tool_list

DEFAULT_RECURSION_LIMIT: Final = 200

_IMAGE_MARKER_RE: Final = re.compile(r"\[IMAGE:(.+?)\]")
_TIME_MARKER_RE: Final = re.compile(r"^\s*\[本条消息真实时间[^\]]*\]\s*")
_node_logger = get_logger("memory_maintain")
# Per-invocation injection seam for the memory-maintenance node's Config: null uses
# Config.default(), tests (and the checkpoint recovery path) set a tmp_path cfg so the
# node never touches real memory without an explicit caller.
_memory_cfg: ContextVar[Config | None] = ContextVar("gacore_memory_cfg", default=None)


def suggested_recursion_limit(max_turns: int | None) -> int:
    """Return a recursion limit that leaves headroom for a full turn budget.

    Each tool round costs two graph steps (model, tools) and a plain answer one (model),
    so max_turns needs a 2x multiplier; the +50 margin absorbs empty-response retries and
    done_hooks loops. Falls back to the module default when max_turns is unknown.
    """
    if max_turns is None:
        return DEFAULT_RECURSION_LIMIT
    return max_turns * 2 + 50


# --------------------------------------------------------------------------- image-aware nodes


def _parse_image_markers(text: str) -> list[str]:
    """Extract image file paths from [IMAGE:path] markers in the message text."""
    return _IMAGE_MARKER_RE.findall(text)


def _text_without_markers(text: str) -> str:
    """Strip [IMAGE:path] markers and return the remaining user text."""
    return _IMAGE_MARKER_RE.sub("", text).strip()


def classify_message(state: GAState) -> dict:
    """Detect [IMAGE:path] markers in the latest HumanMessage and accumulate in pending_images.

    Only looks at the most recent HumanMessage — earlier messages have already been
    processed. Deduplicates by file path so the same image is never stored twice.
    """
    messages = state.get("messages") or []
    if not messages:
        return {}
    last_msg = messages[-1]
    if not isinstance(last_msg, HumanMessage):
        return {}
    content = last_msg.content
    if not isinstance(content, str):
        return {}

    paths = _parse_image_markers(content)
    if not paths:
        return {}

    existing: list[str] = state.get("pending_images") or []
    new_paths = [p for p in paths if p not in existing]
    if new_paths:
        return {"pending_images": existing + new_paths}
    return {}


def _has_text(state: GAState) -> bool:
    """Return True when the latest HumanMessage has real text beyond [IMAGE:] markers."""
    messages = state.get("messages") or []
    if not messages:
        return False
    last_msg = messages[-1]
    if not isinstance(last_msg, HumanMessage):
        return False
    content = last_msg.content
    if not isinstance(content, str):
        return False
    return bool(_text_without_markers(content))


def route_after_classify(state: GAState) -> str:
    """Conditional routing: wait_for_text if images present without text, else process."""
    pending = state.get("pending_images") or []
    if pending and not _has_text(state):
        return "wait"
    return "process"


def wait_for_text(state: GAState) -> dict:
    """Interrupt and wait until the user provides text alongside the accumulated images.

    When the frontend sends Command(update=...) with more images (no text), the node
    re-executes from the top, sees still no text, and interrupts again. When
    Command(resume=text) arrives, the resume value is added as a HumanMessage.
    """
    while True:
        if _has_text(state):
            return {}

        pending = state.get("pending_images") or []
        answer = interrupt({
            "waiting_for_text": True,
            "pending_count": len(pending),
        })

        # Resumed with text (Command(resume=text))
        if isinstance(answer, str) and answer.strip():
            return {"messages": [HumanMessage(content=answer)]}

        # Resumed with update only (Command(update=...) for more images):
        # state is already updated, loop back to check again.


def route_after_wait(state: GAState) -> str:
    """After wait_for_text returns, route to the core agent process node."""
    return "process"


def cleanup_images(state: GAState) -> dict:
    """Strip [IMAGE:path] markers from all HumanMessages and clear pending_images.

    Called after the core agent completes a turn. Removing markers before the state
    is checkpointed prevents old [IMAGE:path] tags from leaking into future turns
    and causing the model to "accumulate" references to past images.
    """
    messages = state.get("messages") or []
    cleaned: list = []
    for msg in messages:
        if isinstance(msg, HumanMessage) and isinstance(msg.content, str):
            new_content = _text_without_markers(msg.content)
            if new_content:
                cleaned.append(HumanMessage(content=new_content, id=msg.id))
        else:
            cleaned.append(msg)
    # rollover_context is a one-shot injection: clear it here so it only appears in
    # the first turn's system prompt (see context.build_system_prompt). output_mode
    # is the same one-shot: proposal mode must never leak into later turns.
    return {"messages": cleaned, "pending_images": [], "rollover_context": None, "output_mode": None}


def _maintenance_text(text: str) -> str:
    """Strip frontend-injected markers before feeding memory maintenance.

    The QQ frontend prefixes every user message with a ``[本条消息真实时间 ...]`` clock
    anchor for the chat model; maintenance only cares about the user's own words. Keeping
    the anchor would let its date tokens dominate the embedding similarity (a bare "哈喽"
    used to match dated portrait lines) and pollute the judge's "新信号".
    """
    cleaned = _IMAGE_MARKER_RE.sub("", text)
    cleaned = _TIME_MARKER_RE.sub("", cleaned)
    return cleaned.strip()


def _last_user_text(messages) -> str:
    """Return the text of the most recent HumanMessage, or '' if none/empty."""
    if not messages:
        return ""
    for raw in reversed(messages):
        if isinstance(raw, HumanMessage):
            text = _maintenance_text(content_text(raw.content))
            if text:
                return text
    return ""


# Background memory-maintenance dispatch: the graph node must return immediately so a
# cold embedding import / model load / judge LLM call never delays reply delivery.
# Workers are daemons (best-effort, must not block process shutdown) and serialized by a
# lock so concurrent turns never write memory or the audit rollup at the same time.
_MAINTENANCE_LOCK = threading.Lock()
_MAINTENANCE_THREADS_LOCK = threading.Lock()
_MAINTENANCE_THREADS: set[threading.Thread] = set()


def _run_maintenance(cfg: Config, last: str) -> None:
    """Run one trigger → judge → apply → audit pass (executed on the worker thread)."""
    _start = time.monotonic()
    try:
        trigger = CombinedTrigger(
            keyword=KeywordTrigger.from_config(cfg),
            vector=VectorTrigger(),
        )
        if not trigger.probe(last).triggered:
            return
        try:
            judge = build_llm_judge(cfg)
            res = maintain_once(cfg, last, judge, trigger=trigger)
        except Exception as exc:  # noqa: BLE001 — never let maintenance break a turn
            _node_logger.error("memory_maintain failed", error_type=type(exc).__name__, error=str(exc))
            res = {"action": "ERROR", "triggered": True, "updated": False, "error": str(exc)}
        # Vector sync is now owned by persist_entry (inside apply), not this node — every
        # memory write path (here or the active tool) resyncs through the single helper.
        record_audit(cfg, res, trigger=trigger, ms=int((time.monotonic() - _start) * 1000))
    except Exception as exc:  # noqa: BLE001 — trigger/audit must never break a turn either
        _node_logger.error("memory_maintain gate failed", error_type=type(exc).__name__, error=str(exc))


def _maintenance_worker(cfg: Config, last: str) -> None:
    try:
        with _MAINTENANCE_LOCK:
            _run_maintenance(cfg, last)
    except Exception as exc:  # noqa: BLE001 — worker must die quietly, never leak an exception
        _node_logger.error("memory_maintain worker failed", error_type=type(exc).__name__, error=str(exc))
    finally:
        with _MAINTENANCE_THREADS_LOCK:
            _MAINTENANCE_THREADS.discard(threading.current_thread())


def wait_for_memory_maintenance(timeout: float | None = None) -> bool:
    """Block until all dispatched background maintenance workers finish.

    Returns True when every worker completed before ``timeout`` (``None`` waits forever).
    Production never waits on this; tests use it to drain workers deterministically.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        with _MAINTENANCE_THREADS_LOCK:
            pending = list(_MAINTENANCE_THREADS)
        if not pending:
            return True
        for worker in pending:
            if worker.ident is None:
                time.sleep(0.005)
                continue
            if deadline is None:
                worker.join()
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                worker.join(remaining)
        with _MAINTENANCE_THREADS_LOCK:
            if not _MAINTENANCE_THREADS:
                return True
        if deadline is not None and time.monotonic() >= deadline:
            return False


def memory_maintain(state: GAState, cfg: Config | None = None) -> dict:
    """Event-driven long-term memory maintenance (阶段二): trigger → judge → apply → sync.

    Runs after the core agent answers a turn. The combined trigger (keyword gate OR
    semantic recall) decides whether the latest user text warrants a long-term-memory
    judgment; the LLM judge classes it MERGE / NEW / NOOP; a write is persisted and —
    when the portrait actually changed — resynced into the pgvector store so later
    messages can recall it semantically.

    Best-effort and off the critical path by design — trigger probe, judge call and audit
    run on a background worker thread, so a slow cold embedding load never delays reply
    delivery. The node returns ``{}`` immediately; failures degrade to a no-op and the
    daily-sediment path remains the source of truth.
    """
    # Group-chat / non-owner turns are marked "guest": they must never feed the owner's
    # long-term memory. The node still returns {} so the graph edge stays unchanged.
    if state.get("memory_scope") == "guest":
        return {}
    last = _last_user_text(state.get("messages") or [])
    if not last:
        return {}
    resolved_cfg = cfg or _memory_cfg.get() or Config.default()
    worker = threading.Thread(
        target=_maintenance_worker,
        args=(resolved_cfg, last),
        name="gacore-memory-maintain",
        daemon=True,
    )
    with _MAINTENANCE_THREADS_LOCK:
        _MAINTENANCE_THREADS.add(worker)
    try:
        worker.start()
    except Exception as exc:  # noqa: BLE001 — dispatch failure must never break a turn
        with _MAINTENANCE_THREADS_LOCK:
            _MAINTENANCE_THREADS.discard(worker)
        _node_logger.error("memory_maintain dispatch failed", error_type=type(exc).__name__, error=str(exc))
    return {}


@contextmanager
def memory_cfg_context(cfg: Config) -> Iterator[None]:
    """Scope the memory-maintenance node's Config to ``cfg`` (injection seam).

    Tests use this with ``Config.for_tests(tmp_path)`` so the node writes to tmp state
    instead of real memory; production callers may set it to pin a non-default root.
    """
    token = _memory_cfg.set(cfg)
    try:
        yield
    finally:
        _memory_cfg.reset(token)


# --------------------------------------------------------------------------- graph assembly


def _build_core_agent(
    llm: BaseChatModel | None,
    cfg: Config,
    checkpointer: BaseCheckpointSaver,
    tool_list: Sequence[BaseTool] | None = None,
) -> CompiledStateGraph:
    """Build the core agent subgraph (model + tools loop) via create_agent."""
    tools = list(tool_list) if tool_list is not None else build_tool_list(cfg)
    resolved_llm = llm or get_llm(tools, bind_tools=False)
    return create_agent(
        resolved_llm,
        tools=tools,
        state_schema=GAState,
        middleware=[
            ContextCompactionMiddleware(cfg),
            GAPromptMiddleware(cfg),
            ToolOutputBudgetMiddleware(cfg),
            GATurnLogicMiddleware(),
            # Chat runs on LLM_PROVIDER (zhipu) with no cross-provider fallback; one
            # middleware-level retry with backoff absorbs a transient connection reset.
            ModelRetryMiddleware(
                max_retries=1,
                retry_on=(Exception,),
                on_failure=format_agent_error,
                initial_delay=1.0,
                backoff_factor=2.0,
                max_delay=10.0,
            ),
        ],
        checkpointer=checkpointer,
        name="gacore_core",
    )


def build_graph(
    llm: BaseChatModel | None = None,
    cfg: Config | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
    tool_list: Sequence[BaseTool] | None = None,
) -> CompiledStateGraph:
    """Assemble the full image-aware agent graph.

    Topology::

        START → classify_message ─┬─ (images + text →) ─→ process (core agent)
                                  │                          │
                                  └─ (images, no text →) ─→ wait_for_text
                                                               │
                                          Command(update) ────┘  (more images)
                                          Command(resume) ─────→ process → memory_maintain → cleanup_images → END

    The ``process`` node wraps the core create_agent subgraph with the same middleware
    chain (GAPromptMiddleware → GATurnLogicMiddleware → ModelRetryMiddleware).

    Args:
        llm: The chat model (unbound; create_agent binds the tool list itself). When
            None, get_llm() resolves it from the environment.
        cfg: Runtime configuration; defaults to Config.default().
        checkpointer: Persistence backend; defaults to a fresh MemorySaver. Shared
            between the wrapper and the core subgraph.
        tool_list: Optional tool subset bound into the agent. ``None`` keeps the full
            registry; proactive runs pass a single-use ``qq_push`` wrapper instead.
    """
    resolved_cfg = cfg or Config.default()
    resolved_checkpointer = checkpointer or MemorySaver()

    core_agent = _build_core_agent(llm, resolved_cfg, resolved_checkpointer, tool_list)

    workflow = StateGraph(GAState)
    workflow.add_node("classify_message", classify_message)
    workflow.add_node("wait_for_text", wait_for_text)
    workflow.add_node("process", core_agent)

    def _maintain_node(state: GAState) -> dict:
        return memory_maintain(state, cfg=resolved_cfg)

    workflow.add_node("memory_maintain", _maintain_node)
    workflow.add_node("cleanup_images", cleanup_images)

    workflow.add_edge(START, "classify_message")
    workflow.add_conditional_edges(
        "classify_message",
        route_after_classify,
        {"wait": "wait_for_text", "process": "process"},
    )
    workflow.add_conditional_edges(
        "wait_for_text",
        route_after_wait,
        {"process": "process"},
    )
    workflow.add_edge("process", "memory_maintain")
    workflow.add_edge("memory_maintain", "cleanup_images")
    workflow.add_edge("cleanup_images", END)

    return workflow.compile(checkpointer=resolved_checkpointer)


def run_once(
    graph: CompiledStateGraph,
    user_input: str,
    thread_id: str | None = None,
    recursion_limit: int | None = None,
    **extra_state: object,
) -> dict:
    """Run one user turn to completion on a fresh thread and return the final state.

    Builds the initial GAState from the user input plus any extra_state overrides
    (e.g. max_turns for tests), then invokes the compiled graph. Each call uses its own
    thread id so MemorySaver checkpoints never collide between turns.
    """
    state: dict[str, object] = {**new_state(user_input, Config.default()), **extra_state}
    config = {
        "configurable": {"thread_id": thread_id or uuid.uuid4().hex},
        "recursion_limit": recursion_limit or DEFAULT_RECURSION_LIMIT,
    }
    return graph.invoke(state, config)
