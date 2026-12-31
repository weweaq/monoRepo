"""Shared pytest fixtures for gacore graph tests (used by T13-T17).

Fake chat models come from langchain-core 1.5.3:
- GenericFakeChatModel: text-only; built from an iterator of str/AIMessage, advances once per call.
- FakeMessagesListChatModel: built from a list[BaseMessage], cycles through them in order, so it
  can emit AIMessages carrying tool_calls.

Both are subclassed here to support ``bind_tools``: create_agent binds the tool list
internally, so the fakes must accept (and ignore) that call and keep returning themselves.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from langchain_core.language_models.fake_chat_models import (
    FakeMessagesListChatModel,
    GenericFakeChatModel,
)
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.pregel import Pregel

if TYPE_CHECKING:
    from gacore.config import Config

os.environ["GACORE_LOG_ROOT"] = tempfile.mkdtemp(prefix="gacore-pytest-logs-")
# 心跳目录隔离：开发者 shell 里的 GACORE_RUN_DIR 会把心跳写进真实目录，测试一律清掉；
# 需要自定义目录的用例自行 monkeypatch.setenv("GACORE_RUN_DIR", ...)。
os.environ.pop("GACORE_RUN_DIR", None)

from gacore import jsonl_logger as _jsonl_logger  # noqa: E402

# 若在 conftest 生效前已有模块按旧环境建过 sink，显式重置成按测试根目录重建。
_jsonl_logger._sink = None


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_log_root():
    """会话结束后删掉临时日志目录，别在 %TEMP% 里越堆越多。"""
    root = os.environ["GACORE_LOG_ROOT"]
    yield
    shutil.rmtree(root, ignore_errors=True)


class BindableFakeMessagesListChatModel(FakeMessagesListChatModel):
    """FakeMessagesListChatModel that tolerates create_agent's internal bind_tools call."""

    def bind_tools(self, tools: list[Any], **kwargs: Any) -> BindableFakeMessagesListChatModel:
        return self


class BindableGenericFakeChatModel(GenericFakeChatModel):
    """GenericFakeChatModel that tolerates create_agent's internal bind_tools call."""

    def bind_tools(self, tools: list[Any], **kwargs: Any) -> BindableGenericFakeChatModel:
        return self


@pytest.fixture
def tmp_cfg(tmp_path: Path) -> Config:
    """A Config rooted at the pytest tmp dir so tests never touch real project dirs."""
    from gacore.config import Config as _Config

    return _Config.for_tests(tmp_path)


@pytest.fixture
def tool_list(tmp_cfg: Config) -> list[BaseTool]:
    """Every registered tool, built with the tmp cfg."""
    from gacore.tools import build_tool_list

    return build_tool_list(tmp_cfg)


@pytest.fixture
def scripted_llm() -> Callable[[list[str]], BindableGenericFakeChatModel]:
    """Factory: a text-only fake chat model that answers each call with the next string."""

    def _make(contents: list[str]) -> BindableGenericFakeChatModel:
        return BindableGenericFakeChatModel(messages=iter(contents))

    return _make


@pytest.fixture
def message_llm() -> Callable[[list[BaseMessage]], BindableFakeMessagesListChatModel]:
    """Factory: a fake chat model that cycles through BaseMessages, so it can emit tool_calls.

    Tool calls inside the AIMessages must use unique ids (call_1, call_2, ...) and a name/args
    pair matching a registered tool, or the ToolNode lookup will fail.
    """

    def _make(responses: list[BaseMessage]) -> BindableFakeMessagesListChatModel:
        return BindableFakeMessagesListChatModel(responses=responses)

    return _make


@pytest.fixture
def run_graph() -> Callable[..., dict]:
    """Invoke a compiled graph with a user_input string and return the final state.

    A fresh thread_id is used per call so parallel tests never share an interrupt
    checkpoint; recursion_limit defaults to 200.
    """

    def _run(graph: Pregel, user_input: str, *, recursion_limit: int = 200) -> dict:
        config = {
            "configurable": {"thread_id": f"run-graph-{uuid.uuid4().hex}"},
            "recursion_limit": recursion_limit,
        }
        return graph.invoke({"messages": [HumanMessage(content=user_input)]}, config)

    return _run


@pytest.fixture(autouse=True)
def _isolated_place_semantics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离手工语义配置（place_semantics.json）：全测试封闭，绝不读真实 data/。

    需要语义叠加的用例自行 monkeypatch place_semantics.CONFIG_PATH 到 tmp 文件。
    """
    from gacore.langTrack import place_semantics as _ps

    monkeypatch.setattr(_ps, "CONFIG_PATH", tmp_path / "absent_place_semantics.json")


@pytest.fixture(autouse=True)
def _no_real_qq_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    """全测试禁止真实 QQ 出网（2026-10-27 五连推事故）。

    ``scheduler._qq_targets`` 读仓库级真实 ``data/qq_known_users.json``（模块常量，
    不吃测试 tmp root），任何漏 mock 的投递测试都会把测试桩回复真推到用户 QQ。
    通道边界统一封死：known_users 恒空 + send_c2c 假桩；需要测推送语义的用例
    自行 monkeypatch 同名目标覆盖本桩（monkeypatch 同属性后者生效）。
    """
    import gacore.langTrack.qq_push as _qq_push

    monkeypatch.setattr(_qq_push, "load_known_users", lambda: {})
    monkeypatch.setattr(_qq_push, "load_known_groups", lambda: {})

    async def _fake_send_c2c(content, targets, is_sandbox):  # noqa: ANN001
        return {"ok": 0, "failures": list(targets), "errors": {}, "ids": {}}

    async def _fake_send_group(content, targets, is_sandbox):  # noqa: ANN001
        return {"ok": 0, "failures": list(targets), "errors": {}, "ids": {}}

    monkeypatch.setattr(_qq_push, "send_c2c", _fake_send_c2c)
    monkeypatch.setattr(_qq_push, "send_group", _fake_send_group)


@pytest.fixture(autouse=True)
def _no_real_llm_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """全测试禁止真实 LLM 出网（composer 接线后任何未 mock 的场景都可能打到真 API）。

    默认桩让 compose() 走 fail-open（RuntimeError → None → 降级候选池）；
    composer 专项测试自行 monkeypatch ``question_composer._call_llm`` 覆盖本桩。
    """
    import gacore.question_composer as _qc

    def _refuse(prompt):  # noqa: ANN001
        raise RuntimeError("tests must not call the real LLM (stubbed in conftest)")

    monkeypatch.setattr(_qc, "_call_llm", _refuse)

@pytest.fixture(autouse=True)
def _no_vector_recall(monkeypatch):
    """测试封闭性：单测禁止加载 bge 向量模型或访问真实 pgvector。

    ``build_system_prompt`` 会走 RAG 召回，首次调用要加载 bge-small-zh（约 16s/次，
    换机必挂）。召回内容与绝大多数用例的断言无关，这里统一置空；需要验证召回行为的
    用例可自行 monkeypatch 覆盖本 fixture。memory_maintenance 的向量触发/同步同样
    属于真实外部资源（模型 + PG），默认一并封死。
    """
    import gacore.vector_store as vector_store

    # Patch the vector store (not the prompt block) so the call path stays intact for the
    # tests that assert collaboration, while the bge model is never loaded.
    monkeypatch.setattr(vector_store, "recall_context", lambda *a, **k: "")
    monkeypatch.setattr(vector_store, "nearby", lambda *a, **k: [])
    monkeypatch.setattr(vector_store, "nearby_episodic", lambda *a, **k: [])
    monkeypatch.setattr(vector_store, "ensure_schema", lambda *a, **k: None)
    monkeypatch.setattr(vector_store, "ensure_episodic_schema", lambda *a, **k: None)
    monkeypatch.setattr(vector_store, "sync_portrait", lambda *a, **k: {"lines": 0, "stored": 0})
    monkeypatch.setattr(vector_store, "sync_line", lambda *a, **k: {"stored": 0})
    monkeypatch.setattr(vector_store, "sync_episodic_daily", lambda *a, **k: {"stored": 0})


@pytest.fixture(autouse=True)
def _isolated_memory_maintenance(monkeypatch):
    """隔离后台记忆维护：禁止真实 judge LLM 调用，并在用例结束后等待后台线程收尾。"""
    import gacore.graph as graph_mod
    from gacore.memory_maintenance import VERDICT_NOOP, Verdict

    monkeypatch.setattr(
        graph_mod,
        "build_llm_judge",
        lambda _cfg: (lambda _portrait, _fact: Verdict(action=VERDICT_NOOP)),
    )
    yield
    assert graph_mod.wait_for_memory_maintenance(timeout=10)


@pytest.fixture(autouse=True)
def _isolated_qq_default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """QQ handler 里大量 ``Config.default()`` 调用不得落到真实 memory/ 与 data/。

    仅当测试模块已导入 qq（fake botpy shim 之后）才替换，避免无谓加载 botpy。
    """
    import sys

    qq = sys.modules.get("gacore.frontends.qq")
    if qq is None or not hasattr(qq, "Config"):
        yield
        return
    from gacore.config import Config as _Config

    cfg = _Config.for_tests(tmp_path / "qq-isolation")

    class _StubConfig:
        @classmethod
        def default(cls):
            return cfg

        @classmethod
        def for_tests(cls, path):
            return _Config.for_tests(path)

    monkeypatch.setattr(qq, "Config", _StubConfig)
    yield
