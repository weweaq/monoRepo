from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from PIL import Image

# Fake botpy BEFORE importing qq (same shim as test_qq.py).
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_fake_botpy = types.ModuleType("botpy")


class _FakeIntents:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


_fake_botpy.Intents = _FakeIntents
_fake_message = types.ModuleType("botpy.message")
_fake_message.C2CMessage = type("C2CMessage", (), {})
_fake_message.GroupMessage = type("GroupMessage", (), {})
sys.modules.setdefault("botpy", _fake_botpy)
sys.modules.setdefault("botpy.message", _fake_message)

from gacore import middleware as mw  # noqa: E402
from gacore.context import compact_history_summary  # noqa: E402
from gacore.frontends import qq  # noqa: E402
from gacore.frontends.qq import QQApp  # noqa: E402
from gacore.middleware import GAPromptMiddleware  # noqa: E402
from gacore.multimodal import (  # noqa: E402
    LOCAL_IMAGE_BLOCK_TYPE,
    content_text,
    make_local_image_block,
    make_user_content,
    render_messages_for_model,
)
from gacore.state import new_state  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_group_image_cache():
    qq._clear_group_image_cache()
    yield
    qq._clear_group_image_cache()


def _image(path: Path, color=(255, 0, 0)) -> Path:
    Image.new("RGB", (8, 8), color).save(path, format="PNG")
    return path


# --------------------------------------------------------------- group payload/cache


def test_full_group_image_without_mention_is_normalized_but_marked_shadow() -> None:
    data = {
        "id": "img-1",
        "content": "",
        "mentions": [],
        "attachments": [{"url": "https://example.com/a.png", "content_type": "image/png"}],
    }
    out = qq._full_group_at_message_payload(data)
    assert out is not None
    assert out["_bot_mentioned"] is False
    assert out["attachments"][0]["url"] == "https://example.com/a.png"


def test_full_group_mentioned_image_without_text_is_kept() -> None:
    data = {
        "id": "img-2",
        "content": "<@BOT_ID>",
        "mentions": [{"id": "BOT_ID", "is_you": True}],
        "attachments": [{"url": "https://example.com/b.png", "content_type": "image/png"}],
    }
    out = qq._full_group_at_message_payload(data)
    assert out is not None
    assert out["_bot_mentioned"] is True
    assert out["content"] == ""


def test_group_image_cache_keeps_limit_and_expires(tmp_path: Path, monkeypatch) -> None:
    files = []
    for i in range(7):
        p = tmp_path / f"{i}.jpg"
        p.write_bytes(b"img")
        files.append((str(p), "image/jpeg"))
    now = [1000.0]
    monkeypatch.setattr(qq.time, "monotonic", lambda: now[0])

    qq._cache_group_image_entries("group-1", files)
    recent = qq._recent_group_images("group-1")
    assert len(recent) == qq._GROUP_IMAGE_MAX_ITEMS
    assert [path for path, _ in recent] == [p for p, _ in files[-qq._GROUP_IMAGE_MAX_ITEMS:]]

    now[0] += qq._GROUP_IMAGE_TTL_SECONDS + 1
    assert qq._recent_group_images("group-1") == []


@pytest.mark.asyncio
async def test_cache_group_image_message_downloads_and_stores(tmp_path: Path, monkeypatch) -> None:
    img = _image(tmp_path / "saved.png")
    monkeypatch.setattr(
        qq,
        "_download_images_to_memory",
        AsyncMock(return_value=[(str(img), "image/png")]),
    )
    app = QQApp(MagicMock())
    msg = SimpleNamespace(
        id="img-msg",
        group_openid="group-2",
        content="",
        attachments=[SimpleNamespace(url="https://example.com/x.png")],
    )

    await app._cache_group_image_message(msg)

    assert qq._recent_group_images("group-2") == [(str(img), "image/png")]


@pytest.mark.asyncio
async def test_group_text_image_reference_attaches_recent_cached_image(monkeypatch) -> None:
    qq._processed_ids.clear()
    cache_img = qq._cache_group_image_entries
    # Use a real file so _recent_group_images returns it.
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        img = _image(Path(d) / "cached.png")
        cache_img("group-9", [(str(img), "image/png")])
        app = QQApp(MagicMock())
        app._handle_images_v2 = AsyncMock()
        monkeypatch.setattr(qq, "_persist_chat_log", MagicMock())
        monkeypatch.setattr(qq, "legacy_memory_allowed", lambda *a, **k: False)

        msg = MagicMock()
        msg.id = "m-img-ref"
        msg.content = "看下群里的图片 我抽到卡旺卡的一等奖"
        msg.group_openid = "group-9"
        msg.attachments = []
        msg.author = MagicMock()
        msg.author.member_openid = "member-1"
        msg.author.id = "member-1"

        with patch.object(qq, "_ALLOWED", frozenset({"*"})):
            await app.on_message(msg, is_group=True)
            await asyncio.sleep(0)

        app._handle_images_v2.assert_awaited_once()
        kwargs = app._handle_images_v2.await_args.kwargs
        assert kwargs["existing_paths"] == [(str(img), "image/png")]


# --------------------------------------------------------------- multimodal content


def test_render_messages_keeps_only_latest_human_image(tmp_path: Path) -> None:
    img1 = _image(tmp_path / "one.png", (255, 0, 0))
    img2 = _image(tmp_path / "two.png", (0, 0, 255))
    msgs = [
        HumanMessage(content=[{"type": "text", "text": "first"}, make_local_image_block(str(img1))]),
        AIMessage(content="ok"),
        HumanMessage(content=[{"type": "text", "text": "second"}, make_local_image_block(str(img2))]),
    ]

    out = render_messages_for_model(msgs)

    old_blocks = out[0].content
    assert any(b.get("type") == "text" and "历史图片已省略" in b.get("text", "") for b in old_blocks)
    assert all(b.get("type") != "image_url" for b in old_blocks)
    assert "base64" not in json.dumps(old_blocks)

    new_blocks = out[2].content
    image_blocks = [b for b in new_blocks if b.get("type") == "image_url"]
    assert len(image_blocks) == 1
    assert image_blocks[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_content_text_never_includes_image_bytes(tmp_path: Path) -> None:
    img = _image(tmp_path / "pic.png")
    blocks = [{"type": "text", "text": "look"}, make_local_image_block(str(img))]
    text = content_text(blocks)
    assert "look" in text and "[图片]" in text
    assert "base64" not in text


def test_compact_summary_uses_placeholder_for_multimodal_image(tmp_path: Path) -> None:
    img = _image(tmp_path / "pic.png")
    msgs = [HumanMessage(content=[{"type": "text", "text": "看图说话"}, make_local_image_block(str(img))])]
    out = compact_history_summary("", msgs)
    assert "[用户] 看图说话" in out
    assert "[图片]" in out
    assert "base64" not in out
    assert LOCAL_IMAGE_BLOCK_TYPE not in out


def test_inject_prompt_expands_latest_image_and_logging_omits_base64(tmp_path: Path, tmp_cfg, monkeypatch) -> None:
    monkeypatch.setattr(mw, "build_static_system_prompt", lambda state, cfg: "STATIC")
    monkeypatch.setattr(mw, "build_dynamic_context", lambda state, cfg: "DYNAMIC")
    app = GAPromptMiddleware(tmp_cfg)
    img = _image(tmp_path / "current.png")
    state = new_state("fallback", tmp_cfg)
    state["messages"] = [HumanMessage(content=[{"type": "text", "text": "看图"}, make_local_image_block(str(img))])]

    class _Req:
        def __init__(self, st):
            self.state = st

        def override(self, **kwargs):
            return SimpleNamespace(**kwargs)

    req = app._inject_prompt(_Req(state))
    human = [m for m in req.messages if isinstance(m, HumanMessage)][-1]
    assert any(b.get("type") == "image_url" for b in human.content)
    assert isinstance(req.messages[0], SystemMessage)

    serialized = mw._serialize_llm_messages(req)
    assert "base64" not in json.dumps(serialized, ensure_ascii=False)


@pytest.mark.asyncio
async def test_run_agent_builds_multimodal_state(tmp_path: Path, monkeypatch) -> None:
    app = QQApp(MagicMock())
    app._stream_agent = AsyncMock()
    monkeypatch.setattr(app, "_thread_for", lambda _: "thread-multi")
    monkeypatch.setattr(qq, "actor_id_for", lambda openid, companion, card: None)
    img = _image(tmp_path / "turn.png")

    await app._run_agent(
        "chat-multi",
        "这张图里是什么",
        "user-1",
        msg_id="m1",
        is_group=False,
        images=[(str(img), "image/png")],
    )

    state = app._stream_agent.await_args.args[1]
    content = state["messages"][0].content
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "本条消息真实时间" in content[0]["text"]
    assert content[1]["type"] == LOCAL_IMAGE_BLOCK_TYPE
    assert content[1]["path"] == str(img.resolve())


# --------------------------------------------------------------- guidance + fallback


def test_image_request_detection() -> None:
    assert qq._looks_like_image_request("看下群里的图片 我抽到卡旺卡的一等奖") is True
    assert qq._looks_like_image_request("这是今天的截图") is True
    assert qq._looks_like_image_request("今天是什么日子") is False
    assert "不要调用 code_run" in qq._NO_IMAGE_GUIDANCE


@pytest.mark.asyncio
async def test_no_image_guidance_injected_into_agent_turn(monkeypatch) -> None:
    qq._processed_ids.clear()
    app = QQApp(MagicMock())
    enqueued = MagicMock()
    monkeypatch.setattr(app, "_enqueue_agent_turn", enqueued)
    monkeypatch.setattr(qq, "is_mute_request", lambda text: False)
    monkeypatch.setattr(qq, "feedback_route", lambda text: None)
    monkeypatch.setattr(qq, "try_weekly_interaction", lambda cfg, text: None)
    monkeypatch.setattr(qq, "try_answer", lambda cfg, text, allow_bare=True: None)
    monkeypatch.setattr(qq, "_persist_chat_log", MagicMock())

    msg = MagicMock()
    msg.id = "m-no-img"
    msg.content = "看下群里的图片"
    msg.attachments = []
    msg.author = MagicMock()
    msg.author.user_openid = "user-1"
    msg.author.id = "user-1"

    with patch.object(qq, "_ALLOWED", frozenset({"user-1"})):
        await app.on_message(msg, is_group=False)

    text = enqueued.call_args.args[1]
    assert "看下群里的图片" in text
    assert qq._NO_IMAGE_GUIDANCE in text
    assert enqueued.call_args.kwargs["fast"] is False


@pytest.mark.asyncio
async def test_graph_stream_accepts_multimodal_state(tmp_cfg, message_llm, tmp_path: Path) -> None:
    from gacore.graph import build_graph

    img = _image(tmp_path / "graph.png")
    llm = message_llm([AIMessage(content="看到了，是一张红色图片。")])
    graph = build_graph(llm=llm, cfg=tmp_cfg)
    app = QQApp(graph)
    app.send_text = AsyncMock()
    qq._rendered_msg_ids.clear()
    state = new_state(make_user_content("看图", [str(img)]), tmp_cfg)

    await app._stream_agent(
        "chat-mm",
        state,
        {"configurable": {"thread_id": "thread-mm"}},
        msg_id="m-mm",
        is_group=False,
        user_id=None,
    )

    assert app.send_text.await_count >= 1
    sent = "".join(call.args[1] for call in app.send_text.await_args_list)
    assert "看到了" in sent


@pytest.mark.asyncio
async def test_max_turns_without_reply_sends_fallback() -> None:
    class _MaxTurnsGraph:
        async def astream(self, input_data, config, stream_mode="updates"):
            yield {"model": {"jump_to": "end", "exit_reason": "MAX_TURNS_EXCEEDED"}}

    app = QQApp(_MaxTurnsGraph())
    app.send_text = AsyncMock()

    await app._stream_agent(
        "chat-max",
        {},
        {"configurable": {"thread_id": "t-max"}},
        msg_id="m-max",
        is_group=False,
        user_id=None,
    )

    app.send_text.assert_awaited_once()
    assert app.send_text.await_args.args[1] == qq._MAX_TURNS_FALLBACK
