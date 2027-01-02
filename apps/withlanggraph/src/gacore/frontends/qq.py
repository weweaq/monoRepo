"""QQ channel frontend for gacore: connect a QQ Official Bot to the create_agent loop.



Replicates the capability of GA's ``frontends/qqapp.py``: listens for QQ private

(C2C) messages and group @-mentions, runs them through the gacore agent graph, and

sends the response back as markdown. Each QQ user gets their own thread_id so

conversation history is preserved across turns.



Run with::



    python -m gacore.frontends.qq



Environment variables (see .env.example)::



    QQ_APP_ID / QQ_APP_SECRET          QQ Open Platform credentials

    QQ_ALLOWED_USERS = * or openid,...  allowlist (``*`` = public)

    QQ_ADMIN_USERS = * or openid,...    who may trigger /reboot (``*`` = any allowlisted user)

    QQ_LOG_FILE = logs/qq.log           optional log redirect



ask_user interrupts: when the agent graph pauses on an interrupt, the question is

sent to the user and the pending graph config is stored keyed by user_id. The next

message from that user resumes the graph with ``Command(resume=answer)`` — the agent

continues the same turn without restarting.

"""



from __future__ import annotations



import asyncio

import hashlib

import io

import json

import os

import re

import socket

import sys

import threading

import time

import traceback

import uuid

from collections import deque

from collections.abc import Sequence

from contextlib import suppress
from dataclasses import dataclass

from datetime import datetime, timedelta, timezone

from pathlib import Path

from typing import Final



import httpx

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import aiosqlite

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from langgraph.graph.state import CompiledStateGraph

from langgraph.types import Command



from gacore.character import card_name, list_cards
from gacore.companion.config import load_companion_config
from gacore.companion.coordinator import schedule_reflection_check, shutdown_reflection_coordinator
from gacore.companion.identity import (
    ActiveCardError,
    ActiveCardRepository,
    actor_id_for,
    legacy_memory_allowed,
)
from gacore.companion.reply_batch import ReplyBatch, plan_final_reply
from gacore.companion.activity import cancel_on_owner_message
from gacore.companion.commitment import schedule_commitment_extraction
from gacore.companion.follow_up import schedule_watch_extraction
from gacore.companion.mood import refresh_mood
from gacore.companion.outreach import match_reply
from gacore.companion.relationship import refresh_relationship
from gacore.companion.store import CompanionStore, companion_db_path
from gacore.companion.summary import minimize_user_message
from gacore import family_group as family_group_mod
from gacore.config import Config, load_dotenv
from gacore.family_group import FamilyGroupManager, GroupMessageRecord
from gacore.graph import DEFAULT_RECURSION_LIMIT, build_graph
from gacore.heartbeat import DEFAULT_INTERVAL_SECONDS, Heartbeat, run_dir
from gacore.llm import get_llm
from gacore.jsonl_logger import get_logger
from gacore.multimodal import (
    content_text,
    guess_image_suffix,
    make_user_content,
)
from gacore.observability import init_tracing, shutdown_tracing
from gacore.proactive import (
    is_mute_request,
    mute_global,
    record_last_active,
    record_user_emotion,
)
from gacore.qa_store import match_and_record, try_answer
from gacore.redact import redact_text
from gacore.weekly_eval import try_weekly_interaction

from gacore.state import new_state
from gacore.tools.ocr_tools import ocr_image

from gacore.feedback import (
    FeedbackContext,
    analyze_feedback,
    apply_feedback,
    clarify_feedback,
    confirm_feedback,
    draft_from_context,
    feedback_route,
    latest_pending,
    merge_context,
    redeliver_latest,
    save_pending,
)



load_dotenv()



logger = get_logger("qq")



try:

    import botpy

    from botpy.message import C2CMessage, GroupMessage

except Exception:  # noqa: BLE001

    logger.error("Please install qq-botpy to use QQ frontend: pip install qq-botpy")

    sys.exit(1)



# --------------------------------------------------------------------------- config



_APP_ID: str = str(os.environ.get("QQ_APP_ID", "")).strip()

_APP_SECRET: str = str(os.environ.get("QQ_APP_SECRET", "")).strip()

_ALLOWED: frozenset[str] = frozenset(

    str(x).strip() for x in os.environ.get("QQ_ALLOWED_USERS", "*").split(",") if str(x).strip()

)

# Who may trigger /reboot. Empty = nobody; "*" = anyone in the allowlist; else openid list.

_ADMIN_IDS: frozenset[str] = frozenset(

    str(x).strip() for x in os.environ.get("QQ_ADMIN_USERS", "").split(",") if str(x).strip()

)

_LOG_FILE: str = os.environ.get("QQ_LOG_FILE", "").strip()



_SPLIT_LIMIT: Final = 4500  # QQ markdown message length safety margin
# Companion reply batches: short pause between semantic segments so they read like
# separate instant messages, capped to keep the turn responsive.
_SEGMENT_INTERVAL_SECONDS: Final = 0.3

# Tool traces (``[agent] -> …`` / ``[tools] <- …``) are debugging output, not chat.
# Off by default: they are written to the JSONL log instead of the QQ chat. Set
# QQ_TOOL_TRACE=1 to echo them to the chat again (dev only).
_TOOL_TRACE_ENABLED: Final = (os.environ.get("QQ_TOOL_TRACE", "") or "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

# Burst messages from one user inside this window are merged into a single agent turn.
# Interactive chat turn cap: scheduled jobs keep Config.max_turns (default 40), but a
# single QQ user message must not run 20+ full-context tool loops. 12 is enough for
# multi-step lookups while keeping one turn's cost bounded.
_CHAT_MAX_TURNS: Final = 12
_MAX_TURNS_FALLBACK: Final = (
    "这个问题我查到一半，已经达到本轮工具调用上限，先停在这里。"
    "你可以让我继续，或者把问题拆小一点再问。"
)
_MERGE_WINDOW_SECONDS: Final = 1.2
# A cancelled turn can leave the checkpoint lock busy; never let that hang the merge loop.
_CHECKPOINT_TIMEOUT_SECONDS: Final = 3.0
# If buffered texts are still waiting with no live merge task, a watchdog restarts it.
_MERGE_WATCHDOG_SECONDS: Final = 8.0

# --------------------------------------------------------------------------- fast-reply gate
# Casual one-liners get a *fast* turn, not a second reply implementation: the same
# graph / tools / prompt / delivery / accounting path runs with only the vector-recall
# step skipped (see state.fast_reply). Anything borderline is let through ("fail open")
# so no legitimate question is ever short-circuited.
_FAST_REPLY_MAX_LEN: Final = 5  # only genuinely filler-length messages use the fast turn
_FAST_REPLY_WHITELIST: Final = frozenset({
    "吃饭", "干饭", "饿了", "吃了吗", "吃了么", "早饭", "午饭", "晚饭", "夜宵", "宵夜",
    "睡觉", "睡了", "困了", "午休", "早安", "晚安", "早上好", "下午好", "晚上好",
    "你好", "你好呀", "嗨", "哈喽", "在吗", "在么", "骑车", "出门", "溜达", "散心",
    "无聊", "没事", "没啥", "随便", "好的", "好哦", "知道了", "收到", "嗯嗯", "哈哈",
    "嘿嘿", "嘻嘻", "嘿嘿嘿", "hhhh", "233",
})
# Words that mark a real question/task. Presence forces the message into the full loop.
_INTENT_WORDS: Final = frozenset({
    "如何", "怎么", "为什么", "为啥", "为何", "帮我", "推荐", "建议", "方案", "对比",
    "能否", "能不能", "可不可以", "可以吗", "行不行", "哪个", "哪款", "什么",
    "多少", "几点", "多少钱", "有没有", "是否有", "分析", "总结", "解释", "评价",
    "点评", "处理", "搞定", "安排", "决定", "选择", "给个", "帮个忙",
    # 时间意图词扩充：凡问“几号/几月/星期几/周几/当前/日期/时间”都算真实问题，
    # 强制进完整图走 get_time，避免被短消息门槛一句带过。
    "几号", "几月", "几号了", "星期", "周几", "礼拜", "当前", "日期", "时间",
    "现在几点", "今天几号", "哪一天", "几点了",
    # 内容词否决（2026-10-30）：像「你有自己的记忆了」这种短但有实指内容的话不该走快道。
    "记忆", "特性", "功能", "提交", "代码", "报错", "日志", "数据", "文件", "项目",
    "部署", "重启", "测试", "配置", "实现", "重构", "优化", "修复",
})

# --------------------------------------------------------------------------- Phase 2: multi-option output
# Decision-type questions get a 【方案N】-anchored reply that the sender fans out into
# separate QQ messages.
_PROPOSAL_KEYWORDS: Final = frozenset({
    "推荐", "哪个好", "哪款好", "哪家好", "怎么选", "选哪个", "选什么", "选哪",
    "方案", "对比", "帮我决定", "帮我选", "给个建议", "给点建议", "拿主意", "纠结",
    "建议", "选择", "定夺", "评价一下",
})
_PROPOSAL_RE: Final = re.compile(r"【方案([一二三四五六七八九十百\d]+)】")

_RECONNECT_INITIAL: Final = 5

_RECONNECT_MAX: Final = 300

_HTTP_TIMEOUT: Final = 30  # botpy default (5s) is too short for slow TLS handshakes

_IMAGE_WAIT_TIMEOUT: Final = 300  # seconds the wait_for_text interrupt auto-resumes after
# P1 多问题归因的后台预算：规则层是纯本地计算，只有 LLM 兜底会慢；超时即放弃，
# 用户已经在正常聊天里拿到回复，归因失败不能反过来拖慢或阻断对话。
_QA_MATCH_TIMEOUT: Final = 25



# --------------------------------------------------------------------------- state



_processed_ids: deque[str] = deque(maxlen=2000)          # dedupe by message id

_pending_interrupt: dict[str, dict] = {}                 # chat_id -> graph config awaiting resume

def _user_threads_file() -> Path:

    """Path to the persisted user->thread map (survives process restarts)."""

    return Config.default().root / "data" / "qq_user_threads.json"



def _onboard_pack_file() -> Path:

    """Path to the cross-day onboard memory pack (exported by scheduler.py)."""

    return Config.default().root / "data" / "onboard_pack.json"





def _load_user_threads() -> dict[str, str]:

    """Load persisted user->thread map; missing/corrupt files degrade to {}."""

    try:

        raw = json.loads(_user_threads_file().read_text(encoding="utf-8"))

        return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}

    except Exception:  # noqa: BLE001

        return {}





def _save_user_threads() -> None:

    """Persist user->thread map; best-effort (failure only degrades restart memory)."""

    try:

        path = _user_threads_file()

        path.parent.mkdir(parents=True, exist_ok=True)

        path.write_text(json.dumps(_user_threads, ensure_ascii=False, indent=2), encoding="utf-8")

    except OSError as exc:

        logger.warning(f"failed to persist qq_user_threads.json: {exc}")





_user_threads: dict[str, str] = _load_user_threads()      # user_id -> thread_id (persisted)


_active_card_repo = ActiveCardRepository()


def _set_user_card(user_id: str, card_id: str | None) -> None:
    """Bind the user to a card (None = unbind) in the process cache and on disk.

    The repository is the single writer of ``data/active_cards.json`` so proactive
    outreach reads the same mapping QQ just switched to. Persistence stays best-effort
    (as before): a write failure only degrades restart memory, the live session keeps
    the in-memory value.
    """
    if card_id is None:
        _user_card.pop(user_id, None)
    else:
        _user_card[user_id] = card_id
    try:
        _active_card_repo.set(user_id, card_id)
    except (ActiveCardError, OSError, ValueError) as exc:  # persistence must never break /角色
        logger.warning(
            "failed to persist active_cards.json",
            user=user_id,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


# Process cache of user_id -> active card id. Only _set_user_card() may write it; a
# repository instance is the only component allowed to persist the same mapping, so the
# cache cannot go stale behind our back (revisit if another writer appears).
_user_card: dict[str, str] = _active_card_repo.snapshot()


# Companion stores, one per resolved DB path. Created lazily on the first owner
# message (the schema migration must not run at import time) and only from the
# event loop thread, so the dict needs no lock.
_companion_stores: dict[Path, CompanionStore] = {}


def _companion_store(cfg: Config) -> CompanionStore:
    path = companion_db_path(cfg)
    store = _companion_stores.get(path)
    if store is None:
        store = _companion_stores[path] = CompanionStore.from_config(cfg)
    return store


def _known_users_file() -> Path:
    """Persist per-user QQ identities (openid) for later proactive C2C pushes."""
    return Config.default().root / "data" / "qq_known_users.json"


def _record_known_user(user_id: str) -> None:
    """Record a user's openid (and latest contact time) so qq_push can reach them.

    Best-effort: a corrupt file degrades to an empty map and is overwritten on the
    next message. Keyed by user_id; ``first_seen`` kept, ``last_seen`` updated.
    """
    if not user_id or user_id in ("unknown", "None"):
        return
    try:
        path = _known_users_file()
        try:
            users = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # missing or corrupt -> start fresh
            users = {}
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        entry = users.get(user_id) or {}
        if not entry.get("first_seen"):
            entry["first_seen"] = now
        entry["last_seen"] = now
        users[user_id] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # noqa: BLE001 — best-effort, never block message handling
        logger.warning(f"failed to persist qq_known_users.json: {exc}")

_queued_inputs: dict[str, deque] = {}                    # user_id -> FIFO queue of pending inputs

_pending_image: dict[str, dict] = {}                     # user_id -> pending image batch info

_image_processing: set[str] = set()                      # user_ids currently being processed

_rendered_msg_ids: dict[str, set[str]] = {}              # user_id -> rendered message ids (stream dedupe)

_graph: CompiledStateGraph | None = None

_instance_sock: socket.socket | None = None              # single-instance port, released by /reboot



_msg_seq_counter = 0

_msg_seq_lock = threading.Lock()





def _next_seq() -> int:

    global _msg_seq_counter

    with _msg_seq_lock:

        _msg_seq_counter += 1

        return _msg_seq_counter





def _is_public() -> bool:

    return "*" in _ALLOWED





def _is_admin(user_id: str) -> bool:

    """Whether a user may trigger /reboot. ``*`` = any allowlisted user; empty list = nobody."""

    if not _ADMIN_IDS:

        return False

    if "*" in _ADMIN_IDS:

        return _is_public() or user_id in _ALLOWED

    return user_id in _ADMIN_IDS





# --------------------------------------------------------------------------- image helpers



_IMG_TAG_RE: Final = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.IGNORECASE)

_SUMMARY_TAG_RE: Final = re.compile(r"<summary>.*?</summary>", re.DOTALL)

_IMAGE_MEMORY_DIRNAME: Final = "images"
_IMAGE_MAX_SIDE: Final = 1568
_IMAGE_JPEG_QUALITY: Final = 85
_GROUP_IMAGE_TTL_SECONDS: Final = 600
_GROUP_IMAGE_MAX_ITEMS: Final = 5

# Short-lived group image cache: image messages without @bot are stored here so a
# later "@bot 看下群里的图片" can attach the most recent image(s) to that turn.
_group_image_cache: dict[str, list[dict]] = {}

_IMAGE_REQUEST_RE: Final = re.compile(
    r"(图片|照片|截图|这张图|那张图|这个图|图里|图中|看图|看一?下.{0,4}图|群里.{0,6}图)"
)
_NO_IMAGE_GUIDANCE: Final = (
    "[系统提示：这条消息没有携带图片附件，也没有找到群内近期图片。"
    "如果用户在问某张图片，请直接说明没有收到图片，请他把图片和文字一起重新发送；"
    "不要调用 code_run 或文件搜索工具在磁盘/仓库中寻找图片。]"
)


def _looks_like_image_request(text: str) -> bool:
    """True when the user's text appears to refer to an image."""
    return bool(_IMAGE_REQUEST_RE.search(text or ""))


def _payload_image_urls(data: dict) -> list[str]:
    """Extract image URLs from a raw QQ payload dict (attachments + <img> tags)."""
    urls: list[str] = []
    for att in data.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        url = att.get("url")
        if isinstance(url, str) and url:
            urls.append(url)
    content = str(data.get("content") or "")
    urls.extend(m.group(1) for m in _IMG_TAG_RE.finditer(content))
    return urls


def _prune_group_image_cache(now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    cutoff = current - _GROUP_IMAGE_TTL_SECONDS
    for chat_id in list(_group_image_cache):
        kept = [item for item in _group_image_cache[chat_id] if item.get("ts", 0.0) >= cutoff]
        kept = kept[-_GROUP_IMAGE_MAX_ITEMS:]
        if kept:
            _group_image_cache[chat_id] = kept
        else:
            _group_image_cache.pop(chat_id, None)


def _cache_group_image_entries(
    chat_id: str,
    entries: list[tuple[str, str]],
    msg_id: str | None = None,
) -> None:
    if not chat_id or not entries:
        return
    now = time.monotonic()
    _prune_group_image_cache(now)
    bucket = _group_image_cache.setdefault(chat_id, [])
    for path, mime in entries[-_GROUP_IMAGE_MAX_ITEMS:]:
        bucket.append({"path": str(path), "mime": mime, "ts": now, "msg_id": msg_id})
    _group_image_cache[chat_id] = bucket[-_GROUP_IMAGE_MAX_ITEMS:]


def _recent_group_images(chat_id: str) -> list[tuple[str, str]]:
    _prune_group_image_cache()
    result: list[tuple[str, str]] = []
    for item in _group_image_cache.get(chat_id) or []:
        path = str(item.get("path") or "")
        if path and Path(path).is_file():
            result.append((path, str(item.get("mime") or "image/jpeg")))
    return result


def _clear_group_image_cache() -> None:
    """Test helper: drop all cached group images."""
    _group_image_cache.clear()


async def _fetch_image_bytes(url: str) -> tuple[bytes, str] | None:
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
        content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        return resp.content, content_type
    except Exception:  # noqa: BLE001 — image fetch failure degrades gracefully
        logger.warning(f"QQ image download failed: {url}")
        return None


def _store_image_bytes(raw: bytes, memory_dir: Path, content_type: str = "") -> tuple[str, str] | None:
    """Persist an incoming image under memory/images/<day>/ and return (path, mime)."""
    if not raw:
        return None
    data = raw
    mime = content_type if content_type.startswith("image/") else "image/jpeg"
    suffix = guess_image_suffix(mime)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            img.thumbnail((_IMAGE_MAX_SIDE, _IMAGE_MAX_SIDE))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=_IMAGE_JPEG_QUALITY, optimize=True)
            data = out.getvalue()
            mime = "image/jpeg"
            suffix = ".jpg"
    except Exception:  # noqa: BLE001 — keep original bytes when Pillow cannot decode
        pass
    day = datetime.now(_TZ_SH).strftime("%Y-%m-%d")
    dest = memory_dir / _IMAGE_MEMORY_DIRNAME / day / f"qq_{uuid.uuid4().hex[:12]}{suffix}"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    except OSError as exc:
        logger.warning("QQ image persist failed", error_type=type(exc).__name__, stack_trace=str(exc))
        return None
    return str(dest.resolve()), mime


async def _download_images_to_memory(
    urls: list[str], memory_dir: Path
) -> list[tuple[str, str]]:
    """Download URLs sequentially, resize/persist them, return [(path, mime)]."""
    entries: list[tuple[str, str]] = []
    for url in urls:
        fetched = await _fetch_image_bytes(url)
        if fetched is None:
            continue
        stored = _store_image_bytes(fetched[0], memory_dir, fetched[1])
        if stored is not None:
            entries.append(stored)
    return entries





def _extract_image_urls(data) -> list[str]:

    """Extract image URLs from a QQ message: attachments first, then <img> tags in content."""

    if isinstance(data, dict):
        return _payload_image_urls(data)

    urls: list[str] = []

    attachments = getattr(data, "attachments", None) or []

    for att in attachments:

        if isinstance(att, dict):
            url = att.get("url")
        else:
            url = getattr(att, "url", None)

        if url and isinstance(url, str):

            urls.append(url)

    content = getattr(data, "content", "") or ""

    urls.extend(m.group(1) for m in _IMG_TAG_RE.finditer(content))

    return urls





def _write_bytes(dest: str, content: bytes) -> None:

    """Write downloaded bytes to dest; runs in a worker thread to avoid blocking the loop."""

    with open(dest, "wb") as f:

        f.write(content)





async def _download_image(url: str, dest: str) -> bool:

    """Download an image URL to dest. Returns True on success."""

    try:

        async with httpx.AsyncClient(timeout=30) as client:

            resp = await client.get(url)

            resp.raise_for_status()

        await asyncio.to_thread(_write_bytes, dest, resp.content)

        return True

    except Exception:  # noqa: BLE001 — silent degradation

        logger.warning(f"QQ image download failed: {url}")

        return False





def _build_image_prompt(

    paths: list[str], ocr_texts: dict[str, str], user_text: str, history_path: str | None = None

) -> str:

    """Build a structured prompt for a multimodal user turn.

    The original image(s) are attached to the HumanMessage for the model to see; the
    OCR text below is auxiliary (useful for small print and for later text-only turns).
    When history_path is given, every OCR result is persisted there as JSONL, and the
    prompt tells the agent it can look up past images via file_read.

    """

    n = len(paths)

    blocks: list[str] = []

    for i, path in enumerate(paths, start=1):

        text = ocr_texts.get(path, "")
        if len(text) > 2000:
            text = text[:2000] + "…"

        blocks.append(f"图片 {i}（{path}）：\n{text if text else '（OCR 未识别到文字）'}")

    body = "\n\n".join(blocks)

    prefix = (

        f"[用户发送了 {n} 张图片，原图已随本条消息附上；以下 OCR 文字仅作辅助。"
        f"请直接观察图片本身并结合用户要求分析，直接给出结论，不要复述原始识别文本。]\n{body}"

    )

    if history_path:

        prefix += (

            f"\n\n[历史图片 OCR 记录保存在 {history_path}（JSONL，每行一条，含时间戳与图片路径）。"

            f"当用户询问之前发送过的图片内容时，用 file_read 读取该文件查询，不要猜测。]"

        )

    if user_text:

        return f"{prefix}\n用户原文：{user_text}"

    return prefix





def _persist_chat_log(memory_dir: Path, chat_id: str, user_id: str, direction: str, text: str) -> None:
    """Append one chat line to memory/qq_chat_log.jsonl — the daily-report chat source.

    Schema per line: {"ts": iso+08, "chat_id", "user_id", "direction": "user"|"bot",
    "text"}. The daily info pack's _build_chat reads direction=="user" entries for the
    date; both directions are archived for debugging fidelity. Best-effort: OSError
    only warns (chat must never be blocked by the archive).
    """
    try:
        memory_dir.mkdir(parents=True, exist_ok=True)
        path = memory_dir / "qq_chat_log.jsonl"
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "ts": now,
                        "chat_id": chat_id,
                        "user_id": user_id,
                        "direction": direction,
                        "text": text[:2000],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError as exc:
        logger.error(
            "QQ chat log persist failed",
            error_type=type(exc).__name__,
            stack_trace=str(exc),
        )


def _persist_ocr_history(memory_dir: Path, paths: list[str], ocr_texts: dict[str, str]) -> str | None:

    """Append this batch of OCR results to memory/ocr_history.jsonl; returns the file path.



    Each line is a JSON object: {"ts": iso, "path": image path, "text": recognized text}.

    Returns None when the write fails (degraded: analysis proceeds without history).

    """

    try:

        memory_dir.mkdir(parents=True, exist_ok=True)

        history_path = memory_dir / "ocr_history.jsonl"

        now = datetime.now().astimezone().isoformat(timespec="seconds")

        with history_path.open("a", encoding="utf-8") as fh:

            for path in paths:

                fh.write(

                    json.dumps(

                        {"ts": now, "path": path, "text": ocr_texts.get(path, "")},

                        ensure_ascii=False,

                    )

                    + "\n"

                )

        return str(history_path)

    except OSError as exc:

        logger.error(

            "QQ image OCR history persist failed",

            error_type=type(exc).__name__,

            stack_trace=str(exc),

            context={"paths": paths},

        )

        return None





def _split_text(text: str) -> list[str]:

    """Split a long reply into QQ-safe chunks (newline-aware)."""

    text = (text or "").strip() or "..."

    if len(text) <= _SPLIT_LIMIT:

        return [text]

    parts: list[str] = []

    while len(text) > _SPLIT_LIMIT:

        cut = text.rfind("\n", 0, _SPLIT_LIMIT)

        if cut < _SPLIT_LIMIT * 0.5:

            cut = _SPLIT_LIMIT

        parts.append(text[:cut].rstrip())

        text = text[cut:].lstrip()

    if text:

        parts.append(text)

    return parts or ["..."]


@dataclass(frozen=True)
class SegmentReceipt:
    """Outcome of one QQ-safe chunk sent to the platform."""

    confirmed: bool
    actual_text: str
    provider_message_id: str | None
    outcome_unknown: bool = False


@dataclass(frozen=True)
class SendReceipt:
    """Outcome of a whole reply; confirmed only when every segment is confirmed."""

    confirmed: bool
    segments: tuple[SegmentReceipt, ...]


# Timeout / connection failures mean the platform may already have delivered the
# message. botpy maps HTTP error responses to its own RuntimeError subclasses, so
# anything in this set (or a builtin TimeoutError/ConnectionError) is "unknown"
# and must NOT trigger the plain-text fallback (that would duplicate the send).
_UNKNOWN_SEND_ERROR_NAMES: Final = frozenset(
    {
        "ClientConnectionError",
        "ClientConnectorError",
        "ClientOSError",
        "ClientPayloadError",
        "ClientProxyConnectionError",
        "ConnectionTimeoutError",
        "ServerConnectionError",
        "ServerDisconnectedError",
        "ServerTimeoutError",
        "TimeoutException",
        "ConnectError",
        "ReadError",
        "WriteError",
        "RemoteProtocolError",
        "PoolTimeout",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
    }
)


def _is_send_outcome_unknown(exc: BaseException) -> bool:
    """True when a send may have reached the platform despite raising."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return type(exc).__name__ in _UNKNOWN_SEND_ERROR_NAMES


def _confirmed_prefix(segments: Sequence[SegmentReceipt]) -> tuple[SegmentReceipt, ...]:
    """The leading run of confirmed segments; a later success never bridges a gap."""
    prefix: list[SegmentReceipt] = []
    for segment in segments:
        if not segment.confirmed:
            break
        prefix.append(segment)
    return tuple(prefix)


def _sent_source_id(segments: Sequence[SegmentReceipt]) -> str:
    """Stable source id for one delivery attempt: platform ids plus actually sent text."""
    payload = "\x1f".join(
        f"{segment.provider_message_id or ''}\x1e{segment.actual_text}" for segment in segments
    )
    return "qq-sent:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


_TZ_SH = timezone(timedelta(hours=8))
_WEEK_CN = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def _with_message_timestamp(text: str) -> str:
    """Prefix user text with the authoritative current-clock anchor (UTC+8).

    Every user message enters the graph stamped with the real system time, so the
    "now" the model sees next to the message is unambiguous and can never be confused
    with a time/date quoted inside the content. Pure string transform, always applied
    at every user-message ingress (_run_agent / _resume_agent / image batching).
    """
    now = datetime.now(_TZ_SH)
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    wk = _WEEK_CN[now.weekday()]
    return f"[本条消息真实时间 {ts} {wk} (UTC+8)]\n{text}"


def fast_reply_detect(text: str) -> bool:
    """Gate for the fast (RAG-less) turn used by casual one-liners.

    Returns True when the message is genuinely filler — a greeting, a meal/sleep/
    commute mention or a casual word — AND carries neither an intent word
    (如何/怎么/帮我/推荐/...) nor a content word (记忆/提交/代码/...). Both lists veto
    the fast turn, so a short-but-real topic still gets the full agent loop.

    Conservative by design: borderline messages return False and flow into the full
    agent loop ("fail open") — a legitimate question is never short-circuited.
    """
    t = (text or "").strip()
    if not t:
        return False
    if any(w in t for w in _INTENT_WORDS):
        return False
    if len(t) <= _FAST_REPLY_MAX_LEN:
        return True
    return any(w in t for w in _FAST_REPLY_WHITELIST)


def proposal_detect(text: str) -> bool:
    """True when the message asks for decision support (multi-option reply)."""
    return any(w in (text or "") for w in _PROPOSAL_KEYWORDS)


def _split_by_proposal(text: str) -> list[str]:
    """Split a reply into separate QQ messages, one per 【方案N】 group.

    The first piece is any lead-in before the first anchor (typically a "给你三个方案"
    opener); the trailing piece carries the closing recommendation after the final
    anchor. Returns [text] unchanged when fewer than two anchors are present.
    """
    matches = list(_PROPOSAL_RE.finditer(text or ""))
    if len(matches) < 2:
        return [text]
    parts: list[str] = []
    start = 0
    for m in matches:
        if m.start() > 0 and text[start : m.start()].strip():
            parts.append(text[start : m.start()].strip())
        start = m.start()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts or [text]





# --------------------------------------------------------------------------- bot





def _build_intents() -> botpy.Intents:

    """Subscribe to the events GA's qqapp subscribes to (best-effort by version)."""

    try:

        return botpy.Intents(public_messages=True, direct_message=True)

    except Exception:  # noqa: BLE001

        intents = botpy.Intents.none() if hasattr(botpy.Intents, "none") else botpy.Intents()

        for attr in (

            "public_messages",

            "public_guild_messages",

            "direct_message",

            "direct_messages",

            "c2c_message",

            "c2c_messages",

            "group_at_message",

            "group_at_messages",

        ):

            if hasattr(intents, attr):

                try:

                    setattr(intents, attr, True)

                except (AttributeError, TypeError):

                    pass

        return intents





_GROUP_MENTION_RE = re.compile(r"<@!?[^>]+>")


def _full_group_at_message_payload(data: dict) -> dict | None:

    """Normalize a full-mode GROUP_MESSAGE_CREATE payload.

    Full group-message mode pushes every message through GROUP_MESSAGE_CREATE instead
    of GROUP_AT_MESSAGE_CREATE. Messages that mention the bot are handed to the agent.
    Image-only messages without a mention are normalized too, marked ``_bot_mentioned``
    false so the frontend can cache them for a later "@bot 看下群里的图片" turn without
    replying to the image message itself.
    """
    mentions = data.get("mentions")
    if not isinstance(mentions, list):
        mentions = []

    def _is_you(m: object) -> bool:
        if not isinstance(m, dict):
            return False
        val = m.get("is_you")
        return val is True or str(val).lower() == "true"

    mentioned = any(_is_you(m) for m in mentions)
    has_image = bool(_payload_image_urls(data))

    by_id = {}
    for m in mentions:
        if not isinstance(m, dict):
            continue
        for key in ("member_openid", "id"):
            value = str(m.get(key) or "")
            if value:
                by_id[value] = m

    def _replace(match: re.Match[str]) -> str:
        inner = match.group(0)[2:-1].lstrip("!")
        mention = by_id.get(inner)
        if mention is None or _is_you(mention):
            return " "
        name = str(mention.get("member_nickname") or mention.get("username") or "").strip()
        return f"@{name}" if name else " "

    cleaned = re.sub(r"\s+", " ", _GROUP_MENTION_RE.sub(_replace, str(data.get("content") or ""))).strip()
    if not cleaned and not has_image:
        return None
    out = dict(data)
    out["content"] = cleaned
    out["_bot_mentioned"] = mentioned
    return out


class _FullGroupMessage(GroupMessage):
    """GroupMessage subclass with one extra slot for shadow image caching.

    botpy's GroupMessage uses __slots__ (author, group_openid), so setting a new
    attribute directly on it raises AttributeError and crashes the gateway handler.
    """

    __slots__ = ("_shadow_only",)


def _install_group_full_message_parser() -> None:
    """Teach botpy 1.2.x to parse GROUP_MESSAGE_CREATE (full group-message mode)."""
    from botpy.connection import ConnectionState

    if hasattr(ConnectionState, "parse_group_message_create"):
        return

    def parse_group_message_create(self, payload):
        normalized = _full_group_at_message_payload(payload.get("d") or {})
        if normalized is None:
            return
        message = _FullGroupMessage(self.api, payload.get("id", None), normalized)
        message._shadow_only = not bool(normalized.get("_bot_mentioned", True))
        self._dispatch("group_message_create", message)

    ConnectionState.parse_group_message_create = parse_group_message_create


def _make_bot_class(app: QQApp):

    _install_group_full_message_parser()

    class QQBot(botpy.Client):

        def __init__(self) -> None:

            super().__init__(intents=_build_intents(), ext_handlers=False, timeout=_HTTP_TIMEOUT)



        async def on_ready(self) -> None:

            name = getattr(getattr(self, "robot", None), "name", "QQBot")

            if app._heartbeat is not None:

                # detail 每次写入整体替换：连接线索存 app 上，每次心跳都带上。
                app._hb_detail["connected_at"] = datetime.now(timezone.utc).astimezone().isoformat(
                    timespec="seconds"
                )

                app._hb_detail.pop("retry_in_sec", None)

                app._heartbeat.beat(state="running", **app._hb_detail)

            logger.info(f"QQ bot ready: {name}")



        async def on_c2c_message_create(self, message: C2CMessage) -> None:

            await app.on_message(message, is_group=False)



        async def on_group_at_message_create(self, message: GroupMessage) -> None:

            chat_id = str(getattr(message, "group_openid", "") or "")
            if chat_id and app._family_group_active(chat_id):
                app._cancel_family_gate(chat_id)
            await app.on_message(message, is_group=True)



        async def on_group_message_create(self, message: GroupMessage) -> None:

            is_shadow = getattr(message, "_shadow_only", False) is True
            chat_id = str(getattr(message, "group_openid", "") or "")
            if not is_shadow:
                if chat_id and app._family_group_active(chat_id):
                    app._cancel_family_gate(chat_id)
                await app.on_message(message, is_group=True)
                return
            if _extract_image_urls(message):
                asyncio.create_task(app._cache_group_image_message(message))
            await app._handle_family_group_shadow(message)



        async def on_direct_message_create(self, message) -> None:

            await app.on_message(message, is_group=False)



    return QQBot



async def _heartbeat_loop(heartbeat: Heartbeat, detail: dict[str, object]) -> None:

    """Periodic beat: keeps the last state and re-carries the caller's detail.

    ``detail`` is the live dict owned by QQApp (mutated in place), so durable
    clues such as ``connected_at`` survive every periodic write instead of
    being wiped by the next beat.
    """

    while True:

        await asyncio.sleep(DEFAULT_INTERVAL_SECONDS)

        heartbeat.beat(**detail)





async def _refresh_companion_state_quietly(store: CompanionStore, actor_id: str) -> None:
    """Recompute the relationship projection off-loop; failures never touch the chat.

    Called right after a confirmed event lands (owner ingress and character send), so a
    boundary the owner just stated takes effect on the very next message instead of
    waiting for a nightly job. The projection is a handful of indexed reads plus one
    upsert, hence safe to run per event.
    """
    try:
        await asyncio.to_thread(_refresh_state_sync, store, actor_id)
    except Exception:  # noqa: BLE001 — projection must never break a turn
        logger.warning(
            "companion state refresh failed",
            actor_id=actor_id,
            stack_trace=traceback.format_exc(),
        )


def _refresh_state_sync(store: CompanionStore, actor_id: str) -> None:
    """Worker-thread side: relationship first, then mood (both derived from the same rows)."""
    try:
        refresh_relationship(store, actor_id, "owner")
    finally:
        # Mood is independent of the relationship; a relationship failure must not stop it.
        refresh_mood(store, actor_id, "owner")


class QQApp:

    """Routes QQ messages into the gacore agent loop and sends back replies."""



    label: str = "QQ"

    source: str = "qq"



    def __init__(self, graph: CompiledStateGraph) -> None:

        self.graph = graph

        self.client: botpy.Client | None = None

        # Heartbeat handle bound in start(); on_ready and the reconnect loop update it.
        self._heartbeat: Heartbeat | None = None

        # Durable heartbeat clues (connected_at / retry_in_sec). detail is replaced
        # wholesale on every write, so the app owns them and re-carries them.
        self._hb_detail: dict[str, object] = {"launcher": "qq"}

        self._running_tasks: dict[str, asyncio.Task] = {}  # user_id -> running agent task

        # user_id -> texts waiting in the merge window; a newer message resets the timer.
        self._pending_texts: dict[str, list[str]] = {}
        # user_id -> the single per-user drain loop (debounce + serialized turns).
        self._merge_task: dict[str, asyncio.Task] = {}
        # user_id -> the turn task owned by the loop (cancelled when a newer message lands).
        self._merge_turn: dict[str, asyncio.Task] = {}
        self._merge_last: dict[str, float] = {}
        # Text of a cancelled turn that may not have reached the checkpoint yet.
        self._merge_replay: dict[str, str] = {}
        # user_id -> text of the currently streaming turn (replayed if cancellation
        # happened before its HumanMessage reached the checkpoint).
        self._inflight_text: dict[str, str] = {}
        # user_ids whose in-flight turn is being cancelled for a merge (no stop notice).
        self._merge_cancel: set[str] = set()

        # chat_id -> asyncio.Lock serializing reply batches so two turns never interleave.
        self._delivery_locks: dict[str, asyncio.Lock] = {}
        # chat_id -> token of the batch currently delivering; set() drops unsent segments.
        self._delivery_tokens: dict[str, asyncio.Event] = {}

        # user_id -> whether the whole buffered burst qualifies for the fast turn
        # (AND across the burst: one real question upgrades it to the full turn).
        self._fast_pending: dict[str, bool] = {}

        # user_id -> one-shot rollover injection text, consumed by the first _run_agent
        # turn after a cross-day _maybe_rollover (kept in RAM only; never persisted).
        self._pending_rollover: dict[str, str] = {}

        # user_id -> FeedbackContext accumulating across clarifying turns for one edit
        # (RAM only; cleared once the edit resolves into a pending draft).
        self._feedback_sessions: dict[str, "FeedbackContext"] = {}

        # user_id -> asyncio.Lock serializing feedback handling so two quick messages
        # from the same user can't race on _feedback_sessions.
        self._feedback_locks: dict[str, "asyncio.Lock"] = {}

        # Family-group ambient participation: rolling buffer, cheap social gate and
        # per-group caps. Only configured family groups are touched.
        self._family_group = FamilyGroupManager()
        self._family_gate_tasks: dict[str, asyncio.Task] = {}
        self._family_gate_generation: dict[str, int] = {}



    # --------------------------------------------------------------- sending



    async def _send_markdown(
        self, chat_id: str, content: str, *, is_group: bool, msg_id: str | None
    ) -> SendReceipt:
        """Send text as markdown; fall back to plain only on a definite failure.

        A timeout / connection error is an *unknown* outcome: the platform may have
        delivered the markdown already, so falling back would duplicate the message.
        Only a definite rejection (the API answered with an error) allows the plain
        fallback. Every 4500-char chunk gets its own receipt so a partial send is
        never mistaken for a full one.
        """
        parts = _split_text(content)
        if not self.client:
            return SendReceipt(
                confirmed=False,
                segments=tuple(
                    SegmentReceipt(False, part, None, outcome_unknown=False) for part in parts
                ),
            )

        api = self.client.api.post_group_message if is_group else self.client.api.post_c2c_message
        key = "group_openid" if is_group else "openid"
        segments: list[SegmentReceipt] = []
        for part in parts:
            seq = _next_seq()
            confirmed, provider_id, unknown = await self._attempt_send(
                api,
                {key: chat_id, "msg_type": 2, "markdown": {"content": part}, "msg_id": msg_id, "msg_seq": seq},
            )
            if not confirmed and not unknown:
                confirmed, provider_id, unknown = await self._attempt_send(
                    api,
                    {key: chat_id, "msg_type": 0, "content": part, "msg_id": msg_id, "msg_seq": seq},
                )
            segments.append(SegmentReceipt(confirmed, part, provider_id, outcome_unknown=unknown))

        receipt = SendReceipt(
            confirmed=all(segment.confirmed for segment in segments),
            segments=tuple(segments),
        )
        if not receipt.confirmed:
            logger.error(
                "QQ send not fully confirmed",
                chat_id=chat_id,
                confirmed_segments=sum(1 for segment in segments if segment.confirmed),
                total_segments=len(segments),
                unknown_segments=sum(1 for segment in segments if segment.outcome_unknown),
            )
        return receipt

    @staticmethod
    async def _attempt_send(api, payload: dict) -> tuple[bool, str | None, bool]:
        """One API call → (confirmed, provider_message_id, outcome_unknown)."""
        try:
            result = await api(**payload)
        except Exception as exc:  # noqa: BLE001 — classified, never swallowed silently
            unknown = _is_send_outcome_unknown(exc)
            logger.warning(
                "QQ send attempt failed",
                outcome_unknown=unknown,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return False, None, unknown
        provider_id: str | None = None
        if isinstance(result, dict):
            raw = result.get("id")
            provider_id = str(raw) if raw else None
        elif isinstance(result, str) and result:
            provider_id = result
        return True, provider_id, False

    async def send_text(
        self, chat_id: str, content: str, *, msg_id: str | None = None, is_group: bool = False
    ) -> SendReceipt:
        receipt = await self._send_markdown(chat_id, content, is_group=is_group, msg_id=msg_id)
        # Chat archive is written after the receipt so it only contains text the
        # platform actually confirmed — never a failed or unknown segment.
        confirmed_text = "\n".join(
            segment.actual_text for segment in receipt.segments if segment.confirmed
        )
        if confirmed_text:
            _persist_chat_log(Config.default().memory_dir, chat_id, "", "bot", confirmed_text)
            if is_group and self._family_group_active(chat_id):
                provider_ids = [
                    segment.provider_message_id
                    for segment in receipt.segments
                    if segment.confirmed and segment.provider_message_id
                ]
                self._family_group.record_bot(
                    chat_id, confirmed_text, message_ids=provider_ids
                )
        return receipt

    def _cancel_pending_delivery(self, chat_id: str) -> None:
        """Drop the unsent segments of any batch still delivering to this chat."""
        token = self._delivery_tokens.get(chat_id)
        if token is not None:
            token.set()

    async def _trace_tool_event(
        self,
        chat_id: str,
        text: str,
        *,
        is_group: bool,
        tool: str = "",
        suppress: bool = False,
    ) -> None:
        """Tool traces (``[agent] -> …`` / ``[tools] <- …``) are debugging data, not chat.

        They always go to the JSONL log; the chat bubble only appears when
        ``QQ_TOOL_TRACE=1`` is set for a debugging session. Rationale: a single
        tool-using turn used to emit ~20 such bubbles (with SQL, absolute paths and
        command text) into the private chat, drowning the 1–3 messages the character
        actually says — and they are not something the character "said", so they must
        never be treated as a companion utterance either.
        """
        logger.info("tool trace", tool=tool or "", is_group=is_group, line=text[:300])
        if _TOOL_TRACE_ENABLED and not suppress:
            await self.send_text(chat_id, text, is_group=is_group)

    def _plan_final_reply(self, state: dict, final_text: str) -> ReplyBatch:
        """Plan the final answer into a reply batch.

        Proposal turns keep their 【方案N】 fan-out and stay atomic per proposal; all
        other turns split only for owner C2C companion chats.
        """
        proposal_segments = _split_by_proposal(final_text)
        if len(proposal_segments) > 1:
            return ReplyBatch(logical_turn_id=uuid.uuid4().hex, segments=tuple(proposal_segments))
        mode = "companion" if state.get("companion_context") else "atomic"
        return plan_final_reply(final_text, mode)

    async def _deliver_reply_batch(
        self,
        chat_id: str,
        batch: ReplyBatch,
        *,
        is_group: bool,
        msg_id: str | None = None,
    ) -> list[SendReceipt]:
        """Send one batch segment by segment under the per-chat delivery lock.

        A new message sets the batch token; already confirmed segments stay facts,
        unsent segments are dropped. Batches from different turns never interleave.
        """
        lock = self._delivery_locks.setdefault(chat_id, asyncio.Lock())
        token = asyncio.Event()
        self._delivery_tokens[chat_id] = token
        receipts: list[SendReceipt] = []
        try:
            async with lock:
                for index, segment in enumerate(batch.segments):
                    if token.is_set():
                        break
                    if index:
                        await asyncio.sleep(_SEGMENT_INTERVAL_SECONDS)
                        if token.is_set():
                            break
                    receipts.append(
                        await self.send_text(chat_id, segment, is_group=is_group, msg_id=msg_id)
                    )
        finally:
            if self._delivery_tokens.get(chat_id) is token:
                self._delivery_tokens.pop(chat_id, None)
        return receipts

    # --------------------------------------------------------------- messages



    async def _record_companion_ingress(self, user_id: str, msg_id, content: str) -> None:

        """Record one owner C2C text event (Companion V1).

        Called before every business branch, so commands, feedback, QA, trivial and
        normal agent input all leave a trace. Best-effort by design: any failure is
        logged and the chat proceeds — memory must never block or break a reply.
        """

        try:

            companion = load_companion_config()

            actor_id = actor_id_for(user_id, companion, _user_card.get(user_id))

            if actor_id is None:

                return

            store = _companion_store(Config.default())

            result = await asyncio.to_thread(

                store.append_event,

                kind="user.message.received",

                actor_id=actor_id,

                principal_id="owner",

                source_id=str(msg_id),

                summary=minimize_user_message(content),

                idempotency_key=f"qq-user:{msg_id}",

            )

            # Only a newly inserted event may schedule a reflection check; a replay
            # of the same message must not spend a second model call.
            if result.inserted:

                await _refresh_companion_state_quietly(store, actor_id)

                # V2 收尾：主人的回复既可能接上一次主动触达，也可能取消正在进行中的活动。
                # 两者都只做归因/取消，不发送任何消息；失败由外层 except 吞掉。
                event = await asyncio.to_thread(store.get_event, result.event_id)
                if event is not None:
                    await asyncio.to_thread(
                        match_reply, store, actor_id, "owner", owner_event=event
                    )
                    await asyncio.to_thread(
                        cancel_on_owner_message, store, actor_id, "owner", event
                    )
                    # 主人说"我六点下班" → 后台写一张 watch 卡，到点再问。
                    schedule_watch_extraction(
                        store,
                        actor_id,
                        "owner",
                        event_id=result.event_id,
                        summary=event.summary,
                        occurred_at_ms=event.occurred_at_ms,
                    )

                schedule_reflection_check(actor_id, "owner")

        except Exception:  # noqa: BLE001 — memory write must never break the chat path

            logger.warning("companion ingress write failed", stack_trace=traceback.format_exc())


    async def _record_companion_sent(
        self,
        user_id: str,
        msg_id,
        receipts: Sequence[SendReceipt],
        logical_turn_id: str = "",
    ) -> None:

        """Record one ``agent.message.sent`` event for the confirmed prefix (Companion V1).

        Only segments the platform confirmed, in order from the start, enter the summary;
        a later success never bridges an earlier failure. Zero confirmed segments means
        no event at all. Best-effort: any failure is logged and the reply is unaffected.

        ``logical_turn_id`` (from the reply batch) joins the idempotency key when the
        platform gives no message id, so two identical replies in one chat are two
        events instead of a silent dedupe.
        """

        try:

            companion = load_companion_config()

            actor_id = actor_id_for(user_id, companion, _user_card.get(user_id))

            if actor_id is None:

                return

            segments = [segment for receipt in receipts for segment in receipt.segments]

            prefix = _confirmed_prefix(segments)

            if not prefix:

                logger.warning(
                    "companion sent event skipped: no confirmed segment",
                    total_segments=len(segments),
                )

                return

            summary = "\n".join(segment.actual_text for segment in prefix)

            if len(prefix) < len(segments):

                summary = f"[仅成功发送 {len(prefix)}/{len(segments)} 段]\n{summary}"

                logger.warning(
                    "companion sent event records a confirmed prefix only",
                    confirmed_segments=len(prefix),
                    total_segments=len(segments),
                )

            source_id = _sent_source_id(prefix)

            # Unified redaction: the stored summary is what reflection reads later, so
            # credentials pasted into a reply must never land in companion.db.
            summary = redact_text(summary)

            store = _companion_store(Config.default())

            result = await asyncio.to_thread(

                store.append_event,

                kind="agent.message.sent",

                actor_id=actor_id,

                principal_id="owner",

                source_id=source_id,

                summary=summary,

                # Platform message id is unique per delivery; without one, the logical
                # turn id separates two identical replies that share a text hash.
                idempotency_key=(
                    f"qq-agent:{msg_id}"
                    if msg_id
                    else f"qq-agent:{logical_turn_id}:{source_id}"
                    if logical_turn_id
                    else f"qq-agent:{source_id}"
                ),

            )

            if result.inserted:

                await _refresh_companion_state_quietly(store, actor_id)

                # A promise scan runs off-loop and only for sends that mention a future
                # action; the reply path never waits for that model call.
                schedule_commitment_extraction(
                    store,
                    actor_id,
                    "owner",
                    event_id=result.event_id,
                    kind="agent.message.sent",
                    summary=summary,
                    occurred_at_ms=int(time.time() * 1000),
                )

                schedule_reflection_check(actor_id, "owner")

        except Exception:  # noqa: BLE001 — memory write must never break the chat path

            logger.warning("companion sent write failed", stack_trace=traceback.format_exc())


    async def on_message(self, data, is_group: bool = False) -> None:

        """Main message handler: dedupe -> auth -> route to command / resume / agent."""

        try:

            msg_id = getattr(data, "id", None)

            if not msg_id or msg_id in _processed_ids:

                return



            _processed_ids.append(msg_id)



            content = (getattr(data, "content", "") or "").strip()



            author = getattr(data, "author", None)

            user_id = str(

                getattr(author, "member_openid" if is_group else "user_openid", "")

                or getattr(author, "id", "")

                or "unknown"

            )

            chat_id = str(getattr(data, "group_openid", "") or user_id) if is_group else user_id



            if not _is_public() and user_id not in _ALLOWED:

                logger.warning(f"unauthorized QQ user: {user_id}")

                return

            # Record the user's openid so qq_push.py can reach them proactively.

            _record_known_user(user_id)
            if is_group and self._family_group_active(chat_id):
                mentioned = getattr(data, "_shadow_only", False) is not True
                self._record_family_message(data, mentioned=mentioned)
                if await self._maybe_handle_family_control(data, mentioned=mentioned):
                    return
            # Legacy per-user memory paths are owner C2C only: group members and
            # non-owners must never feed activity/emotion state, cross-day rollover,
            # long-term memory or QA capture.
            memory_owner = legacy_memory_allowed(
                user_id, load_companion_config(), is_group=is_group
            )
            if memory_owner:
                record_last_active(user_id)
                # P2: lightweight emotion tag of the latest user message, persisted to the
                # proactive state so a later outreach can reference it (gentle concern).
                record_user_emotion(user_id, content)

                # Cross-day rollover: on the first message of a new day, swap to a fresh
                # thread and stage yesterday's memory pack for silent first-turn injection.
                # Any failure is swallowed inside — chat must never be blocked by memory.
                await self._maybe_rollover(user_id)

            # A new message supersedes any reply batch still delivering: keep the
            # segments already confirmed, drop the unsent ones, and let the new turn
            # answer immediately.
            self._cancel_pending_delivery(chat_id)


            # --- Image messages: multi-image accumulation via interrupt/resume ---

            image_urls = _extract_image_urls(data)

            if image_urls:

                _persist_chat_log(Config.default().memory_dir, chat_id, user_id, "user", content or "[图片]")

                asyncio.create_task(

                    self._handle_images_v2(chat_id, user_id, image_urls, content, msg_id=msg_id, is_group=is_group)

                )

                return



            if not content:

                return



            # Group image follow-up: an image without @bot was cached moments ago; attach
            # the recent group image(s) to this @bot text turn instead of replying to the
            # image message separately.
            if is_group and _looks_like_image_request(content):
                cached_images = _recent_group_images(chat_id)
                if cached_images:
                    logger.info(
                        "QQ group image attached from cache",
                        group_id=chat_id,
                        count=len(cached_images),
                    )
                    _persist_chat_log(Config.default().memory_dir, chat_id, user_id, "user", content)
                    asyncio.create_task(
                        self._handle_images_v2(
                            chat_id,
                            user_id,
                            [],
                            content,
                            msg_id=msg_id,
                            is_group=True,
                            existing_paths=cached_images,
                        )
                    )
                    return



            # Companion V1: owner C2C text lands in the fact source before any business
            # routing (commands / feedback / QA / trivial / agent all count; images and
            # empty text returned above). Group chats are never recorded.
            if not is_group:

                await self._record_companion_ingress(user_id, msg_id, content)



            logger.info(f"QQ message from {user_id} ({'group' if is_group else 'c2c'}): {content[:80]}")

            # Chat archive: every user text message → memory/qq_chat_log.jsonl, the
            # first-person signal source for the daily-report info pack (2026-09-04).
            _persist_chat_log(Config.default().memory_dir, chat_id, user_id, "user", content)



            # 1) Slash commands — check BEFORE interrupt so /stop works during ask_user.

            if content.startswith("/"):

                if content.strip() == "/stop":

                    _pending_interrupt.pop(chat_id, None)

                await self._handle_command(chat_id, content, user_id=user_id, msg_id=msg_id, is_group=is_group)

                return



            # 1.5) P3「别问了 / 不想回答」：全局静音 7 天。必须早于 QA 裸答捕获与
            #      agent 轮，否则这句会被记成某个开放问题的回答，或变成普通闲聊。
            if is_mute_request(content):

                asyncio.create_task(
                    self._mute_and_reply(chat_id, user_id, msg_id=msg_id, is_group=is_group)
                )

                return



            # 2) If a paused graph exists (wait_for_text interrupt), resume with this text.

            thread_id = _user_threads.get(chat_id)

            if thread_id:

                config = {"configurable": {"thread_id": thread_id}}

                try:

                    state = await self.graph.aget_state(config)

                    if state and state.next:

                        await self._stream_agent(

                            chat_id, Command(resume=content), config,

                            msg_id=msg_id, is_group=is_group, user_id=user_id,

                        )

                        return

                except Exception:  # noqa: BLE001 — get_state 失败视为无暂停图

                    logger.debug("get_state failed, assuming no paused graph", user_id=user_id)



            # 3) If this conversation has a pending ask_user interrupt, resume the graph.
            if chat_id in _pending_interrupt:
                config = _pending_interrupt.pop(chat_id)
                asyncio.create_task(self._resume_agent(chat_id, content, config, msg_id=msg_id, is_group=is_group, user_id=user_id))
                return

            # 3.5) Daily-report feedback: edits / confirms / batch re-send go to the
            #      feedback module, NOT the chatty agent loop. Keeps fixes off the graph.
            #      An active clarification session also routes ANY message back to the
            #      feedback loop, since the user's answer may not carry intent keywords.
            route = feedback_route(content)

            # 3.55) 周报评分/候选捕获（P4）：pending 期间「4 3」评分与「1/-2/0」候选操作，
            #       优先于 QA 捕获（纯数字消息在 pending 期间归周报交互）。仅 owner C2C。
            weekly_reply = None
            if memory_owner:
                try:
                    weekly_reply = try_weekly_interaction(Config.default(), content)
                except Exception:  # noqa: BLE001 — 周报捕获失败绝不影响正常聊天
                    weekly_reply = None
            if weekly_reply is not None:
                asyncio.create_task(
                    self.send_text(chat_id, weekly_reply, msg_id=msg_id, is_group=is_group)
                )
                return

            # 3.6) 想问你回答捕获（P3，决策 8：不走订正阶梯）：显式 [Qn] 引用或唯一
            #      开放问题时的裸短答，命中即确认并 return，不进 feedback、不进 agent 轮。
            #      仅 owner C2C：群聊/非 owner 的回答不写入 owner 的 QA 账本。
            qa_reply = None
            if memory_owner:
                try:
                    qa_reply = try_answer(Config.default(), content, allow_bare=route is None)
                except Exception:  # noqa: BLE001 — qa 捕获失败绝不影响正常聊天
                    qa_reply = None
            if qa_reply is not None:
                asyncio.create_task(
                    self.send_text(chat_id, qa_reply, msg_id=msg_id, is_group=is_group)
                )
                return

            # 3.65) P1 多问题回答归因：显式锚点与唯一开放问题的裸答已在上一步拦截；
            #       这里只对"多问题并存时的自然语言回答"做后台归因（规则 + LLM 兜底），
            #       命中静默落账，未命中或超时都不影响本条消息继续走正常聊天/反馈链路。
            if memory_owner and route is None and user_id not in self._feedback_sessions:
                asyncio.create_task(self._match_qa_background(content))

            if route is not None or user_id in self._feedback_sessions:
                asyncio.create_task(
                    self._handle_feedback(chat_id, content, user_id, route, msg_id=msg_id, is_group=is_group)
                )
                return

            # Image mention without any available image (no attachment, no cached group
            # image): keep the model from searching the filesystem; guide it to ask for
            # the image instead.
            image_request = _looks_like_image_request(content)
            turn_text = f"{content}\n\n{_NO_IMAGE_GUIDANCE}" if image_request else content

            # Fast-reply gate: filler-length casual words take the same agent path with
            # vector recall skipped (state.fast_reply); tools stay bound so any turn the
            # model decides needs a tool still executes. Fail-open.
            fast = fast_reply_detect(content) and not image_request

            # 4) Normal agent turn — buffered so a burst merges into one run.

            self._enqueue_agent_turn(chat_id, turn_text, user_id, msg_id=msg_id, is_group=is_group, fast=fast)



        except Exception:  # noqa: BLE001 — top-level message handler crash guard

            logger.error("QQ on_message error", stack_trace=traceback.format_exc())

            traceback.print_exc()



    async def _mute_and_reply(self, chat_id, user_id, *, msg_id=None, is_group=False) -> None:
        """P3：把「别问了 / 不想回答」落成 7 天全局静音，并给一句确认。

        静音只拦主动消息，用户主动聊天不受影响。落盘失败只记日志，确认照常发出。
        """
        try:
            await asyncio.to_thread(mute_global, Config.default(), user_id)
        except Exception:  # noqa: BLE001 — 静音失败不能阻断对话
            logger.debug("proactive mute failed", stack_trace=traceback.format_exc())
        await self.send_text(
            chat_id,
            "好，接下来 7 天我不主动打扰你，有事随时叫我。",
            msg_id=msg_id,
            is_group=is_group,
        )

    async def _match_qa_background(self, content: str) -> None:
        """P1：多问题自然语言回答的后台归因（不拦截消息，失败静默）。

        规则层纯本地、命中即落账；规则分落在 0.45–0.7 且消息够长时才走一次轻量
        LLM 分类。整个过程放进线程 + ``wait_for`` 兜底，任何异常只记 debug。
        """
        try:
            await asyncio.wait_for(
                asyncio.to_thread(match_and_record, Config.default(), content),
                timeout=_QA_MATCH_TIMEOUT,
            )
        except Exception:  # noqa: BLE001 — 归因失败绝不影响聊天主链路
            logger.debug("background qa match failed", stack_trace=traceback.format_exc())

    async def _handle_feedback(self, chat_id, content, user_id, route, *, msg_id=None, is_group=False):
        """Edit/confirm/resend router for the daily-report feedback loop (off the chat graph).

        Intercepts ``edit`` messages (create a pending draft, or ask the LLM host to elicit
        missing details), ``confirm`` (apply the newest — or an explicitly id''d — pending
        draft to the truth source, no re-send), and ``redeliver`` (batch-send one
        consolidated revision). A per-user lock stops concurrent messages from racing on the
        clarification session.
        """
        lock = self._feedback_locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            await self._handle_feedback_locked(chat_id, content, user_id, route, msg_id=msg_id, is_group=is_group)

    async def _handle_feedback_locked(self, chat_id, content, user_id, route, *, msg_id, is_group):
        try:
            cfg = Config.default()
            if route == "confirm":
                id_match = re.search(r"#([0-9a-fA-F]{4,12})", content or "")
                if id_match:
                    res = confirm_feedback(cfg, id_match.group(1))
                    if res.get("status") != "ok":
                        await self.send_text(chat_id, f"生效失败：{res.get('msg', '')}", msg_id=msg_id, is_group=is_group)
                        return
                    fb_tag = f"{res['section']}-{res['index']}"
                else:
                    fb = latest_pending(cfg)
                    if fb is None:
                        await self.send_text(chat_id, "当前没有待确认的订正草稿。", msg_id=msg_id, is_group=is_group)
                        return
                    res = apply_feedback(cfg, fb)
                    if res.get("status") != "ok":
                        await self.send_text(chat_id, f"生效失败：{res.get('msg', '')}", msg_id=msg_id, is_group=is_group)
                        return
                    fb_tag = f"{res['section']}-{res['index']}"
                # apply_correction(auto)：锚点能定位=原样替换；定位不到=自动升级 LLM 最小修订，
                # 与评审页同一语义。提示语让用户知道实际走了哪条路径。
                how = "已按原样替换" if res.get("mode_used") == "verbatim" else "锚点未能定位，已自动改用最小修订"
                await self.send_text(
                    chat_id,
                    f"✅ 已生效「{fb_tag}」（{how}）。可继续改；全部改完回复「确认重发」统一重发。",
                    msg_id=msg_id, is_group=is_group,
                )
                return
            if route == "redeliver":
                res = redeliver_latest(cfg)
                if res.get("status") == "ok":
                    await self.send_text(chat_id, f"✅ 已统一重发 {res['date']} 修订后的日报。", msg_id=msg_id, is_group=is_group)
                elif res.get("status") == "noop":
                    await self.send_text(chat_id, "当前没有已确认但未重发的修改。", msg_id=msg_id, is_group=is_group)
                else:
                    await self.send_text(chat_id, f"重发失败：{res.get('msg', '')}", msg_id=msg_id, is_group=is_group)
                return
            # route == "edit"
            new_ctx = analyze_feedback(content, cfg)
            base_ctx = self._feedback_sessions.get(user_id)
            ctx = merge_context(base_ctx, new_ctx) if base_ctx else new_ctx
            fb = draft_from_context(ctx)
            if fb is not None:
                self._feedback_sessions.pop(user_id, None)
                save_pending(cfg, fb)
                # 审计记录在「确认」时由 apply_correction 统一落盘（含 mode/replaced_from）；
                # 提交阶段只进 pending 草稿——未确认的订正不进 ③ 重生成的注入底座。
                kind = "订正" if fb.intent == "fix" else "追加"
                await self.send_text(
                    chat_id,
                    f"已记为一笔订正【#{fb.id[:6]}】（{fb.section}-{fb.index} · {kind}）。"
                    "回复「确认」生效；可继续下一条，全部改完回复「确认重发」统一重发。",
                    msg_id=msg_id, is_group=is_group,
                )
                return
            # Clarification needed: keep the partial ctx, then ask the LLM host.
            self._feedback_sessions[user_id] = ctx
            try:
                llm = get_llm([], bind_tools=False)
            except Exception:  # noqa: BLE001 - missing key: fall back to a deterministic ask
                llm = None
            if llm is None:
                reply = "请补充：哪天、哪个节、第几条、改成什么（或补充什么）？"
            else:
                reply = await clarify_feedback(llm, cfg, ctx, date=ctx.date)
            await self.send_text(chat_id, reply, msg_id=msg_id, is_group=is_group)
        except Exception:  # noqa: BLE001 - feedback loop must never crash the message handler
            logger.error("QQ feedback handler error", stack_trace=traceback.format_exc())
            await self.send_text(chat_id, "反馈处理出错，请稍后重试。", msg_id=msg_id, is_group=is_group)

    async def _maybe_rollover(self, user_id: str) -> None:
        """Silently roll the user onto a fresh thread on the first message of a new day.

        Reads data/onboard_pack.json (exported by scheduler.py after the daily-report
        job). When the pack exists, its date is earlier than today and the user is
        still on the thread referenced by the pack:

        1. keep the old thread's SQLite checkpoint (history stays searchable),
        2. mint a new thread_id (qq-{user_id}-{uuid8}) and persist the map,
        3. stage the pack content (daily summaries + long-term persona) for silent
           injection into the first agent turn; nothing is shown to the user,
        4. delete the pack so the rollover happens exactly once per day.

        Every failure path degrades to "skip injection, keep chatting" — memory is a
        bonus feature, never a single point of failure.
        """
        try:
            cfg = Config.default()
            if not cfg.rollover.enabled:
                return
            pack_path = _onboard_pack_file()
            if not pack_path.is_file():
                return
            pack = json.loads(pack_path.read_text(encoding="utf-8"))
            if not isinstance(pack, dict):
                return
            pack_date = str(pack.get("date") or "").strip()
            today = datetime.now().date().isoformat()
            # Not ready yet (pack written today) or malformed date → do nothing.
            if not pack_date or pack_date >= today:
                return
            payload = pack.get("payload") if isinstance(pack.get("payload"), dict) else {}
            prev_thread = str(pack.get("prev_thread_id") or "").strip()
            current_thread = _user_threads.get(user_id)
            # Double protection against re-rollover: the user already moved off the
            # thread this pack refers to → nothing to do, just clear the pack.
            if prev_thread and current_thread and current_thread != prev_thread:
                pack_path.unlink(missing_ok=True)
                logger.info("rollover skipped: thread already moved past pack", user_id=user_id)
                return

            # 1) Keep the old checkpoint (no delete) — only mint a fresh thread id.
            new_thread = f"qq-{user_id}-{uuid.uuid4().hex[:8]}"
            _user_threads[user_id] = new_thread
            _save_user_threads()

            # 2) Stage the silent injection for the first turn.
            daily = str(payload.get("daily_summary_md") or "").strip()
            long_term = str(payload.get("long_term_md") or "").strip()
            parts = []
            if daily:
                parts.append(f"[昨日日报摘要]\n{daily}")
            if long_term:
                parts.append(f"[长期画像]\n{long_term}")
            inject_text = "\n\n".join(parts)
            if inject_text:
                self._pending_rollover[user_id] = inject_text

            logger.info(
                "cross-day rollover executed",
                user_id=user_id,
                old_thread=current_thread,
                new_thread=new_thread,
                pack_date=pack_date,
                injected_chars=len(inject_text),
            )

            # 3) Clear the pack — one rollover per day.
            try:
                pack_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"failed to remove onboard_pack.json: {exc}")
        except Exception:  # noqa: BLE001 — rollover must never block chatting
            logger.error("rollover skipped (safe fallback to normal chat)", stack_trace=traceback.format_exc())



    # --------------------------------------------------------------- image batching



    async def _process_image(self, user_id: str) -> None:

        """Process image batches for one user until none remain.



        The batch is kept in ``_pending_image`` while downloading/OCR-ing so text

        arriving in that window merges into ``pending["text"]`` (same dict reference)

        instead of spawning a competing task that would cancel this one. When the

        user gave no text, the prompt tells the model to call ``wait_for_text``, which

        pauses the graph (interrupt) until the user's follow-up text resumes it.

        """

        try:

            while True:

                pending = _pending_image.get(user_id)

                if pending is None:

                    return

                chat_id = pending["chat_id"]

                is_group = pending["is_group"]

                try:

                    await self.send_text(chat_id, "识别中...", msg_id=pending["msg_id"], is_group=is_group)



                    os.makedirs("temp", exist_ok=True)

                    paths: list[str] = []

                    for i, url in enumerate(pending["urls"], start=1):

                        dest = os.path.abspath(f"temp/qq_img_{user_id}_{i}_{int(time.time())}.jpg")

                        if await _download_image(url, dest):

                            paths.append(dest)



                    if not paths:

                        _pending_image.pop(user_id, None)

                        await self.send_text(chat_id, "图片处理失败，请重试", is_group=is_group)

                        continue



                    # OCR locally first so the agent receives the recognized text directly

                    # in its prompt and can ANALYZE it, instead of being asked to call

                    # ocr_image itself (which would echo the raw tool result back).

                    ocr_texts: dict[str, str] = {}

                    for path in paths:

                        try:

                            result = await asyncio.to_thread(ocr_image.invoke, {"path": path})

                            ocr_texts[path] = str((result or {}).get("text") or "")

                        except Exception:  # noqa: BLE001 — per-image OCR failure degrades to empty text

                            logger.error("QQ image OCR failed", stack_trace=traceback.format_exc(), context={"path": path})

                            ocr_texts[path] = ""



                    # Take the batch (and any text merged in while we were working).

                    final = _pending_image.pop(user_id, None) or pending

                    user_text = final.get("text") or ""



                    history_path = _persist_ocr_history(Config.default().memory_dir, paths, ocr_texts)

                    prompt = _build_image_prompt(paths, ocr_texts, user_text, history_path=history_path)

                    if not user_text:

                        prompt += (

                            "\n\n[用户只发送了图片，没有附带任何文字说明。你必须先调用 wait_for_text "

                            "工具询问用户希望你对这张图片做什么（例如：描述图片内容、解释图中文字、分析问题），"

                            "等待用户回复后再继续分析。]"

                        )

                    logger.info(f"QQ image OCR from {user_id}: {len(paths)} image(s)")

                    await self._run_agent(chat_id, prompt, user_id, msg_id=final.get("msg_id"), is_group=is_group)

                except Exception:  # noqa: BLE001 — silent degradation

                    logger.error("QQ image handling error", stack_trace=traceback.format_exc())

                    _pending_image.pop(user_id, None)

                    await self.send_text(chat_id, "图片处理失败，请重试", is_group=is_group)

        finally:

            _image_processing.discard(user_id)



    def _start_agent_turn(self, chat_id: str, text: str, user_id: str, *, msg_id: str | None, is_group: bool) -> None:

        """Create the agent task for a plain text turn and register it for /stop."""

        task = asyncio.create_task(self._run_agent(chat_id, text, user_id, msg_id=msg_id, is_group=is_group))

        self._running_tasks[user_id] = task



    async def _drain_queue(self, user_id: str) -> None:

        """After a turn ends, start the next queued input for this user (FIFO)."""

        if self._running_tasks.get(user_id) is not None and not self._running_tasks[user_id].done():

            return

        q = _queued_inputs.get(user_id)

        if not q:

            return

        kind, payload = q.popleft()

        if kind == "text":

            chat_id, content, _uid, msg_id, is_group = payload

            self._start_agent_turn(chat_id, content, user_id, msg_id=msg_id, is_group=is_group)



    async def _auto_resume_image(self, user_id: str, chat_id: str, is_group: bool) -> None:

        """Timeout safety net: a wait_for_text interrupt auto-resumes if the user stays silent."""

        await asyncio.sleep(_IMAGE_WAIT_TIMEOUT)

        config = _pending_interrupt.pop(chat_id, None)

        if config is not None:

            await self._resume_agent(chat_id, "直接分析这张图片", config, msg_id=None, is_group=is_group, user_id=user_id)



    # --------------------------------------------------------------- image handling



    # --------------------------------------------------------------- commands



    async def _handle_command(

        self, chat_id: str, cmd: str, *, user_id: str, msg_id: str | None, is_group: bool

    ) -> None:

        op = (cmd or "").split()[0].lower()

        if op == "/help":

            return await self.send_text(

                chat_id,

                "📖 命令列表:\n"

                "/help — 显示帮助\n"

                "/new — 开启新对话(清空上下文)\n"

                "/角色 — 查看/切换人物卡(如: /角色 inoue)\n"
                "/status — 查看当前会话状态\n"

                "/stop — 停止当前任务\n"

                "/reboot — 重启服务(管理员)",

                msg_id=msg_id,

                is_group=is_group,

            )

        if op == "/reboot":

            # Only admins may restart the whole process (reloads code, clears all state).

            if not _is_admin(user_id):

                return await self.send_text(chat_id, "⛔ 无权限", msg_id=msg_id, is_group=is_group)

            await self.send_text(chat_id, "✅ 正在重启，请稍候...", msg_id=msg_id, is_group=is_group)

            await asyncio.sleep(0.5)  # let the confirm message flush before the process dies

            if _instance_sock:

                _instance_sock.close()  # release the single-instance port for the new process

            os.execv(sys.executable, [sys.executable, __file__])

            return

        if op == "/new":

            old_thread = _user_threads.pop(chat_id, None)

            if old_thread:

                try:

                    await self.graph.checkpointer.adelete_thread(old_thread)

                except (KeyError, ValueError, LookupError):

                    pass

            _pending_image.pop(user_id, None)

            _image_processing.discard(user_id)

            _queued_inputs.pop(user_id, None)

            return await self.send_text(chat_id, "✅ 已开启新对话", msg_id=msg_id, is_group=is_group)

        if op == "/角色":

            parts = (cmd or "").split()
            if len(parts) == 1:
                cur = _user_card.get(user_id)
                cur_name = card_name(Config.default(), cur) if cur else None
                lines = [f"🎭 当前角色: {cur_name or '无(默认助手)'}", "可用角色:"]
                cards = list_cards(Config.default())
                if cards:
                    for card in cards:
                        lines.append(f"  /角色 {card.id} — {card.name}")
                else:
                    lines.append("  (config/assets/characters/ 下暂无人物卡)")
                lines.append("输入 /角色 <id> 切换，/角色 off 退出扮演")
                return await self.send_text(chat_id, "\n".join(lines), msg_id=msg_id, is_group=is_group)

            target = parts[1]
            # Group chats must never switch or clear the owner's C2C card: the card map
            # is keyed by openid, so a group `/角色` would silently rewrite the private
            # chat persona. Listing stays available (read-only).
            if is_group:
                return await self.send_text(
                    chat_id,
                    "🔒 群聊里不能切换角色，请私聊我再用 /角色 <id>。",
                    msg_id=msg_id,
                    is_group=is_group,
                )
            if target == "off":
                old_thread = _user_threads.pop(user_id, None)
                if old_thread:
                    try:
                        await self.graph.checkpointer.adelete_thread(old_thread)
                    except (KeyError, ValueError, LookupError):
                        pass
                _pending_image.pop(user_id, None)
                _image_processing.discard(user_id)
                _queued_inputs.pop(user_id, None)
                _set_user_card(user_id, None)
                return await self.send_text(chat_id, "🍃 已退出角色扮演，回到默认助手。", msg_id=msg_id, is_group=is_group)

            name = card_name(Config.default(), target)
            if name is None:
                return await self.send_text(chat_id, f"🧭 没找到卡片「{target}」，试试 /角色 看看有哪些。", msg_id=msg_id, is_group=is_group)

            # 切换角色 = 新开一段对话(复用 /new 的清理逻辑,历史互不串戏)
            old_thread = _user_threads.pop(user_id, None)
            if old_thread:
                try:
                    await self.graph.checkpointer.adelete_thread(old_thread)
                except (KeyError, ValueError, LookupError):
                    pass
            _pending_image.pop(user_id, None)
            _image_processing.discard(user_id)
            _queued_inputs.pop(user_id, None)
            _set_user_card(user_id, target)
            return await self.send_text(chat_id, f"🎭 已切换为「{name}」。新的冒险开始了——说吧，想聊什么?", msg_id=msg_id, is_group=is_group)

        if op == "/status":

            thread_id = _user_threads.get(chat_id)

            has_pending = "有" if chat_id in _pending_interrupt else "无"

            return await self.send_text(

                chat_id,

                f"🟢 会话状态:\nthread: {thread_id or '未创建'}\n待回复中断: {has_pending}",

                msg_id=msg_id,

                is_group=is_group,

            )

        if op == "/stop":

            task = self._running_tasks.get(user_id)

            if task is not None and not task.done():

                task.cancel()

                return await self.send_text(chat_id, "⏹️ 正在停止任务...", msg_id=msg_id, is_group=is_group)

            return await self.send_text(chat_id, "⏹️ 当前无运行中的任务", msg_id=msg_id, is_group=is_group)

        await self.send_text(chat_id, "未知命令,输入 /help 查看", msg_id=msg_id, is_group=is_group)



    # --------------------------------------------------------------- agent



    def _thread_for(self, conversation_id: str) -> str:

        """Return (or create) the thread for a conversation key.

        C2C passes user_id; groups pass chat_id (group_openid), so private and group
        histories stay isolated and all group members share one group thread.
        """

        if conversation_id not in _user_threads:

            _user_threads[conversation_id] = f"qq-{conversation_id}-{uuid.uuid4().hex[:8]}"
            _save_user_threads()


        return _user_threads[conversation_id]



    # --------------------------------------------------- family group gate

    def _family_group_active(self, chat_id: str) -> bool:
        settings = self._family_group.settings
        return bool(settings.enabled and family_group_mod.is_family_group(chat_id))

    def _record_family_message(
        self, message, *, mentioned: bool
    ) -> GroupMessageRecord | None:
        """Add one inbound family-group message to the rolling buffer (deduped by id)."""
        chat_id = str(getattr(message, "group_openid", "") or "")
        if not chat_id or not self._family_group_active(chat_id):
            return None
        author = getattr(message, "author", None)
        if getattr(author, "bot", False) is True:
            return None
        speaker_id = str(
            getattr(author, "member_openid", "")
            or getattr(author, "id", "")
            or getattr(author, "user_openid", "")
            or ""
        )
        content = str(getattr(message, "content", "") or "").strip()
        urls = _extract_image_urls(message)
        has_image = bool(urls)
        if not content and not has_image:
            return None
        text = content
        if has_image:
            text = f"{text} [图片]" if text else "[图片]"
        return self._family_group.record_human(
            chat_id,
            msg_id=getattr(message, "id", None),
            speaker_id=speaker_id,
            text=text,
            has_image=has_image,
            mentioned_bot=mentioned,
            is_image_only=has_image and not content,
        )

    def _cancel_family_gate(self, chat_id: str) -> None:
        self._family_gate_generation[chat_id] = self._family_gate_generation.get(chat_id, 0) + 1
        task = self._family_gate_tasks.pop(chat_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _message_references_bot(self, message, chat_id: str) -> bool:
        reference = getattr(message, "message_reference", None)
        referenced_id = getattr(reference, "message_id", None) if reference is not None else None
        return self._family_group.is_reply_to_bot(chat_id, referenced_id)

    async def _maybe_handle_family_control(
        self, message, *, mentioned: bool
    ) -> bool:
        """Handle natural-language mute/unmute targeted at 韩立 without an LLM call."""
        chat_id = str(getattr(message, "group_openid", "") or "")
        if not chat_id or not self._family_group_active(chat_id):
            return False
        content = str(getattr(message, "content", "") or "").strip()
        settings = self._family_group.settings
        addressed = bool(
            mentioned
            or family_group_mod.is_bot_addressed(content, settings.aliases)
            or self._message_references_bot(message, chat_id)
        )
        action = family_group_mod.detect_social_control(
            content, settings.aliases, addressed=addressed
        )
        if action is None:
            return False
        if action == "mute":
            self._family_group.mute(chat_id)
            self._cancel_family_gate(chat_id)
            await self.send_text(
                chat_id,
                "好，我先安静一会儿，需要时再叫我。",
                msg_id=getattr(message, "id", None),
                is_group=True,
            )
            logger.info("family group control", group_id=chat_id, action="mute")
            return True
        was_muted = self._family_group.is_muted(chat_id)
        if not was_muted:
            return False
        self._family_group.unmute(chat_id)
        await self.send_text(
            chat_id,
            "好，我出来了。",
            msg_id=getattr(message, "id", None),
            is_group=True,
        )
        logger.info("family group control", group_id=chat_id, action="unmute")
        return True

    async def _handle_family_group_shadow(self, message) -> None:
        """Handle a non-mentioned family-group message from full-mode dispatch."""
        try:
            chat_id = str(getattr(message, "group_openid", "") or "")
            if not chat_id or not self._family_group_active(chat_id):
                return
            record = self._record_family_message(message, mentioned=False)
            if record is None:
                return
            # Any newer human message supersedes a pending gate check (debounce).
            self._cancel_family_gate(chat_id)
            if await self._maybe_handle_family_control(message, mentioned=False):
                return
            content = str(getattr(message, "content", "") or "").strip()
            addressed = bool(
                family_group_mod.is_bot_addressed(content, self._family_group.settings.aliases)
                or self._message_references_bot(message, chat_id)
            )
            if addressed:
                await self.on_message(message, is_group=True)
                return
            if record.is_image_only:
                return
            if not self._family_group.is_interjection_candidate(chat_id, record):
                return
            self._schedule_family_gate(chat_id, message, record)
        except Exception:  # noqa: BLE001 — passive routing must never crash the gateway
            logger.warning(
                "QQ family group routing failed",
                stack_trace=traceback.format_exc(),
            )

    def _schedule_family_gate(
        self, chat_id: str, message, record: GroupMessageRecord
    ) -> None:
        self._family_gate_generation[chat_id] = self._family_gate_generation.get(chat_id, 0) + 1
        generation = self._family_gate_generation[chat_id]
        old = self._family_gate_tasks.pop(chat_id, None)
        if old is not None and not old.done():
            old.cancel()
        self._family_gate_tasks[chat_id] = asyncio.create_task(
            self._run_family_gate(chat_id, generation, message, record)
        )

    async def _run_family_gate(
        self, chat_id: str, generation: int, message, record: GroupMessageRecord
    ) -> None:
        try:
            settings = self._family_group.settings
            if settings.debounce_s > 0:
                await asyncio.sleep(settings.debounce_s)
            if self._family_gate_generation.get(chat_id) != generation:
                return
            if not self._family_group_active(chat_id):
                return
            allowed, cap_reason = self._family_group.can_interject(chat_id)
            if not allowed:
                logger.debug(
                    "family gate skipped",
                    group_id=chat_id,
                    reason=cap_reason,
                    msg_id=record.msg_id,
                )
                return
            started = time.monotonic()
            speak, reason = await self._family_group.evaluate_gate(chat_id, record)
            logger.info(
                "family gate decision",
                group_id=chat_id,
                action="SPEAK" if speak else "SILENT",
                reason=reason,
                latency_ms=round((time.monotonic() - started) * 1000, 1),
                msg_id=record.msg_id,
            )
            if self._family_gate_generation.get(chat_id) != generation:
                return
            if not speak:
                return
            allowed, cap_reason = self._family_group.can_interject(chat_id)
            if not allowed:
                logger.info(
                    "family gate speak dropped by cap",
                    group_id=chat_id,
                    reason=cap_reason,
                    msg_id=record.msg_id,
                )
                return
            self._family_group.record_interjection(chat_id)
            current = asyncio.current_task()
            if self._family_gate_tasks.get(chat_id) is current:
                self._family_gate_tasks.pop(chat_id, None)
            await self.on_message(message, is_group=True)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — gate failures must stay silent
            logger.warning(
                "QQ family gate task failed",
                group_id=chat_id,
                stack_trace=traceback.format_exc(),
            )
        finally:
            current = asyncio.current_task()
            if self._family_gate_tasks.get(chat_id) is current:
                self._family_gate_tasks.pop(chat_id, None)

    async def _cache_group_image_message(self, message) -> None:
        """Download and cache an unmentioned group image for a later @bot follow-up."""
        try:
            chat_id = str(getattr(message, "group_openid", "") or "")
            urls = _extract_image_urls(message)
            if not chat_id or not urls:
                return
            entries = await _download_images_to_memory(urls, Config.default().memory_dir)
            if not entries:
                return
            _cache_group_image_entries(chat_id, entries, getattr(message, "id", None))
            logger.info("QQ group image cached", group_id=chat_id, count=len(entries))
        except Exception:  # noqa: BLE001 — cache must never block message handling
            logger.warning("QQ group image cache failed", stack_trace=traceback.format_exc())



    async def _handle_images_v2(

        self,

        chat_id: str,

        user_id: str,

        image_urls: list[str],

        content: str,

        *,

        msg_id: str | None,

        is_group: bool,

        existing_paths: list[tuple[str, str]] | None = None,

    ) -> None:

        """Download/cache images and route to a paused graph or a fresh multimodal turn.

        Paused graph: images are injected via Command(update=...) as legacy [IMAGE:path]
        markers. Fresh turn: OCR runs as auxiliary text and the original images are
        attached to a multimodal HumanMessage via ``_run_agent(images=...)``.
        """

        entries: list[tuple[str, str]] = list(existing_paths or [])
        if not entries:
            entries = await _download_images_to_memory(image_urls, Config.default().memory_dir)
        paths = [path for path, _mime in entries]
        if not paths:
            if image_urls:
                await self.send_text(chat_id, "图片处理失败，请重试", msg_id=msg_id, is_group=is_group)
            return
        if is_group:
            _cache_group_image_entries(chat_id, entries, msg_id)



        config = {"configurable": {"thread_id": self._thread_for(chat_id)}}



        # Check for a paused graph (wait_for_text interrupt).

        try:

            state = await self.graph.aget_state(config)

            if state and state.next:

                # Inject images via Command(update); classify_message picks up new paths.

                # Merge with existing pending_images so previous images are preserved.

                existing_images: list[str] = (state.values or {}).get("pending_images") or []

                all_images = existing_images + paths

                parts = [f"[IMAGE:{p}]" for p in paths]

                if content:

                    parts.append(content)

                update = {

                    "pending_images": all_images,

                    "messages": [HumanMessage(content=_with_message_timestamp("\n".join(parts)))],  # 图片消息同样贴当前真实时间

                }

                await self._stream_agent(

                    chat_id, Command(update=update), config,

                    msg_id=msg_id, is_group=is_group, user_id=user_id,

                )

                return

        except Exception:  # noqa: BLE001 — 暂停图检查失败，降级为新会话

            logger.debug("paused graph check failed, starting fresh", user_id=user_id)



        # No paused graph — start a fresh one. OCR the images for the prompt.

        ocr_texts: dict[str, str] = {}

        for path in paths:

            try:

                result = await asyncio.to_thread(ocr_image.invoke, {"path": path})

                ocr_texts[path] = str((result or {}).get("text") or "")

            except Exception:  # noqa: BLE001 — 单图 OCR 失败降级为空文本

                ocr_texts[path] = ""



        prompt = _build_image_prompt(paths, ocr_texts, content)

        _persist_ocr_history(Config.default().memory_dir, paths, ocr_texts)

        asyncio.create_task(
            self._run_agent(
                chat_id,
                prompt,
                user_id,
                msg_id=msg_id,
                is_group=is_group,
                images=entries,
            )
        )



    async def _run_agent(

        self,
        chat_id: str,
        text: str,
        user_id: str,
        *,
        msg_id: str | None,
        is_group: bool,
        fast: bool = False,
        images: list[tuple[str, str]] | None = None,

    ) -> None:

        """Run one agent turn from scratch (new HumanMessage appended to the user's thread).

        ``fast`` only skips vector recall. Tools stay bound on every turn: the model can
        still decide to call one, and a misclassified short command can still execute.
        """

        # chat_id is the conversation key: user_id for C2C, group_openid for groups.
        # Using it here keeps private owner history and group history isolated.
        thread_id = self._thread_for(chat_id)

        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": DEFAULT_RECURSION_LIMIT}

        current_card = _user_card.get(user_id)
        # Self memory is owner C2C only: group chats and non-owners never carry a
        # companion identity into the graph, so they cannot read the owner's reflections.
        companion_context = None
        memory_owner = legacy_memory_allowed(
            user_id, load_companion_config(), is_group=is_group
        )
        if not is_group:
            actor_id = actor_id_for(user_id, load_companion_config(), current_card)
            if actor_id:
                companion_context = {"actor_id": actor_id, "principal_id": "owner"}

        user_input = make_user_content(
            _with_message_timestamp(text), [path for path, _mime in images]
        ) if images else _with_message_timestamp(text)
        family_context = None
        if is_group and self._family_group_active(chat_id):
            recent = self._family_group.format_context(
                chat_id,
                limit=self._family_group.settings.recent_for_context,
                exclude_msg_id=msg_id,
            )
            family_context = recent or None
        state = new_state(
            user_input,
            Config.default(),
            active_card=current_card,
            companion_context=companion_context,
            fast_reply=fast,
            memory_scope="owner" if memory_owner else "guest",
            family_context=family_context,
        )  # 进入图前贴上当前真实时间
        # Interactive chat runs shorter than scheduled jobs: cap one user turn's
        # model/tool loop so a single question cannot trigger 20+ full-context calls.
        state["max_turns"] = min(int(state.get("max_turns") or 40), _CHAT_MAX_TURNS)

        # Consume the staged cross-day rollover injection on this first turn.
        rollover_text = self._pending_rollover.pop(chat_id, None)
        if rollover_text:
            state["rollover_context"] = rollover_text

        # Phase 2: ask the model for a 【方案N】-anchored reply when the user is deciding.

        if proposal_detect(text):

            state["output_mode"] = "proposal"

        await self._stream_agent(
            chat_id,
            state,
            config,
            msg_id=msg_id,
            is_group=is_group,
            user_id=user_id,
        )

    # ------------------------------------------------------- burst merge

    def _enqueue_agent_turn(
        self,
        chat_id: str,
        content: str,
        user_id: str | None,
        *,
        msg_id: str | None,
        is_group: bool,
        fast: bool = False,
    ) -> None:
        """Buffer a text turn; a burst from one user is merged into a single run.

        ``fast`` rides along with the buffered text: a merged burst only stays fast
        when every message in it qualifies (one real question upgrades the whole turn).
        """
        if user_id is None:
            asyncio.create_task(
                self._run_agent(chat_id, content, user_id, msg_id=msg_id, is_group=is_group, fast=fast)
            )
            return

        self._pending_texts.setdefault(user_id, []).append(content)
        self._fast_pending[user_id] = self._fast_pending.get(user_id, True) and fast
        self._merge_last[user_id] = time.monotonic()

        loop = self._merge_task.get(user_id)
        if loop is not None and not loop.done():
            # Supersede the in-flight text turn now; the loop restarts after the window.
            turn = self._merge_turn.get(user_id) or self._running_tasks.get(user_id)
            if turn is not None and not turn.done() and user_id in self._inflight_text:
                self._merge_cancel.add(user_id)
                turn.cancel()
            # Belt and braces: if the merge loop dies (deadlock/exception) the buffered
            # text must still be answered, so a watchdog restarts it after a grace delay.
            asyncio.create_task(
                self._merge_watchdog(chat_id, user_id, msg_id=msg_id, is_group=is_group)
            )
            return

        self._merge_task[user_id] = asyncio.create_task(
            self._merge_loop(chat_id, user_id, msg_id=msg_id, is_group=is_group)
        )

    async def _merge_loop(
        self,
        chat_id: str,
        user_id: str,
        *,
        msg_id: str | None,
        is_group: bool,
    ) -> None:
        """Debounce one user's texts, then run one turn at a time until the buffer drains."""
        try:
            while True:
                while True:
                    idle = time.monotonic() - self._merge_last.get(user_id, 0.0)
                    if idle >= _MERGE_WINDOW_SECONDS:
                        break
                    await asyncio.sleep(_MERGE_WINDOW_SECONDS - idle)

                texts = self._pending_texts.pop(user_id, [])
                if not texts:
                    return
                fast = self._fast_pending.pop(user_id, False)
                merged = "\n".join(texts)

                replay = self._merge_replay.pop(user_id, None)
                if replay and not await self._turn_input_in_checkpoint(chat_id, replay):
                    merged = f"{replay}\n{merged}"
                    fast = False  # a replayed turn may have been a full one

                running = self._running_tasks.get(user_id)
                if running is not None and not running.done():
                    if user_id in self._inflight_text:
                        self._merge_cancel.add(user_id)
                        running.cancel()
                        with suppress(asyncio.CancelledError):
                            await running
                        self._merge_cancel.discard(user_id)
                        inflight = self._inflight_text.pop(user_id, None)
                        if inflight and not await self._turn_input_in_checkpoint(chat_id, inflight):
                            merged = f"{inflight}\n{merged}"
                            fast = False  # the cancelled turn may have been a full one
                    else:
                        # ask_user resume / image turn: not replayable as plain text,
                        # so let it finish instead of cancelling it.
                        try:
                            await running
                        except asyncio.CancelledError:
                            pass
                        except Exception:  # noqa: BLE001 — must not block the merge
                            pass

                self._inflight_text[user_id] = merged
                turn = asyncio.create_task(
                    self._run_agent(chat_id, merged, user_id, msg_id=msg_id, is_group=is_group, fast=fast)
                )
                self._merge_turn[user_id] = turn
                try:
                    await turn
                except asyncio.CancelledError:
                    if user_id in self._merge_cancel:
                        prior = self._merge_replay.get(user_id)
                        self._merge_replay[user_id] = f"{prior}\n{merged}" if prior else merged
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                finally:
                    self._merge_cancel.discard(user_id)
                    if self._merge_turn.get(user_id) is turn:
                        self._merge_turn.pop(user_id, None)
                    if self._inflight_text.get(user_id) == merged:
                        self._inflight_text.pop(user_id, None)

                if not self._pending_texts.get(user_id):
                    return
        finally:
            self._merge_task.pop(user_id, None)

    async def _merge_watchdog(
        self,
        chat_id: str,
        user_id: str,
        *,
        msg_id: str | None,
        is_group: bool,
    ) -> None:
        """Restart a stalled merge loop so buffered messages are never silently dropped."""
        await asyncio.sleep(_MERGE_WATCHDOG_SECONDS)
        if not self._pending_texts.get(user_id):
            return
        loop = self._merge_task.get(user_id)
        if loop is not None and not loop.done():
            return
        logger.warning("merge loop stalled, restarting", user_id=user_id)
        self._merge_task[user_id] = asyncio.create_task(
            self._merge_loop(chat_id, user_id, msg_id=msg_id, is_group=is_group)
        )

    async def _turn_input_in_checkpoint(self, conversation_id: str, text: str) -> bool:
        config = {"configurable": {"thread_id": self._thread_for(conversation_id)}}
        try:
            state = await asyncio.wait_for(
                self.graph.aget_state(config), timeout=_CHECKPOINT_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            # A just-cancelled turn may still hold the checkpoint lock. Treat it as a miss
            # (the caller replays the text) instead of hanging the whole merge loop.
            logger.warning("checkpoint read timed out, replaying in-flight text", user_id=conversation_id)
            return False
        except Exception:  # noqa: BLE001 — unknown checkpoint must not lose the message
            return False
        messages = (getattr(state, "values", None) or {}).get("messages") or []
        for message in reversed(messages):
            if isinstance(message, HumanMessage):
                return text in content_text(message.content)
        return False

    async def _resume_agent(

        self, chat_id: str, answer: str, config: dict, *, msg_id: str | None, is_group: bool, user_id: str

    ) -> None:

        """Resume a paused (ask_user) turn with the user's answer."""
        await self._stream_agent(
            chat_id, Command(resume=_with_message_timestamp(answer)), config, msg_id=msg_id, is_group=is_group, user_id=user_id
        )

    async def _stream_agent(

        self,

        chat_id: str,

        input_data,

        config: dict,

        *,

        msg_id: str | None,

        is_group: bool,

        user_id: str | None,

    ) -> None:

        """Stream graph updates: render tool calls, tool results, final answer; handle interrupts.



        The wrapper graph nests the compiled create_agent subgraph as the ``process`` node

        and ``cleanup_images`` returns the full message list, so ``stream_mode="updates"``

        emits the same messages in multiple chunks (and previous turns' messages inside

        later turns' full-state chunks). Tracking rendered message ids per user keeps each

        message sent exactly once.

        Tool traces are log-only unless ``QQ_TOOL_TRACE=1``.

        """

        graph = self.graph

        reply_parts: list[str] = []
        exit_reason: str | None = None

        # Companion turns never show tool traces, even with QQ_TOOL_TRACE=1: the owner
        # only wants the character's own words in that chat.
        silent_traces = isinstance(input_data, dict) and bool(input_data.get("companion_context"))

        rendered: set[str] = _rendered_msg_ids.setdefault(user_id, set()) if user_id is not None else set()

        # Seed the dedupe set with every message id already persisted in this thread's
        # checkpoint BEFORE this turn starts. Otherwise, after a process restart the
        # RAM-only rendered set is empty and the cleanup_images node (which returns the
        # FULL message list) would replay previously delivered AIMessages into reply_parts,
        # gluing whole past answers onto the current reply. Best-effort: any failure just
        # leaves the set empty (history replay guard degraded, same as before).
        if user_id is not None:
            try:
                prior = await graph.aget_state(config)
                for msg in (prior.values or {}).get("messages") or []:
                    mid = getattr(msg, "id", None)
                    if mid:
                        rendered.add(mid)
            except Exception:  # noqa: BLE001 — checkpoint read is a nicety, never block the turn
                logger.debug("failed to seed rendered ids from checkpoint", user_id=user_id)

        current_task = asyncio.current_task()

        if current_task is not None and user_id is not None:

            # Cancel any previous running task for this user before registering the new one.

            old = self._running_tasks.get(user_id)

            if old is not None and not old.done():

                old.cancel()

            self._running_tasks[user_id] = current_task

        try:

            try:

                # No "思考中..." placeholder at all (2026-10-30): the user only wants
                # the character's own words in the chat. A long turn therefore stays
                # silent until its first real reply segment is ready.
                async for chunk in graph.astream(input_data, config, stream_mode="updates"):

                    # ask_user interrupt: store config, send question, wait for next message.

                    if "__interrupt__" in chunk:

                        interrupts = chunk["__interrupt__"]

                        if interrupts:

                            value = getattr(interrupts[0], "value", None)

                            if isinstance(value, dict) and "question" in value:

                                _pending_interrupt[chat_id] = config

                                question = str(value.get("question") or "?")

                                options = value.get("options")

                                if isinstance(options, list) and options:

                                    await self.send_text(

                                        chat_id, f"[ask_user] {question}\n(选项: {', '.join(str(o) for o in options)})",

                                        is_group=is_group,

                                    )

                                else:

                                    await self.send_text(chat_id, f"[ask_user] {question}", is_group=is_group)

                                return

                            if isinstance(value, dict) and "waiting_for_text" in value:

                                # wait_for_text interrupt: graph paused, waiting for user text

                                count = value.get("pending_count", 0)

                                await self.send_text(

                                    chat_id, f"[image] 已收到 {count} 张图片，请发送文字说明...",

                                    is_group=is_group,

                                )

                                return

                        continue



                    for update in chunk.values():

                        if not isinstance(update, dict):

                            continue

                        if update.get("exit_reason"):
                            exit_reason = str(update.get("exit_reason"))

                        for message in update.get("messages", []):

                            mid = getattr(message, "id", None)

                            if mid is not None and mid in rendered:

                                continue  # already sent by an earlier chunk (or an earlier turn)

                            if isinstance(message, AIMessage):

                                if message.tool_calls:

                                    for call in message.tool_calls:

                                        name = call.get("name", "?")

                                        if name == "ask_user":

                                            await self._trace_tool_event(
                                                chat_id, "[agent] -> ask_user", is_group=is_group,
                                                suppress=silent_traces,
                                            )

                                        else:

                                            args = call.get("args") or {}

                                            await self._trace_tool_event(

                                                chat_id,
                                                f"[agent] -> {name}({', '.join(f'{k}={v}' for k, v in args.items())})",

                                                is_group=is_group,

                                                tool=name,

                                                suppress=silent_traces,

                                            )

                                elif message.content:

                                    reply_parts.append(str(message.content))

                            elif isinstance(message, ToolMessage):

                                content = str(message.content)

                                if len(content) > 200:

                                    content = content[:197] + "..."

                                await self._trace_tool_event(
                                    chat_id, f"[tools] <- {content}", is_group=is_group,
                                    suppress=silent_traces,
                                )

                            if mid is not None:

                                rendered.add(mid)



                # Stream finished: send the final answer (if not already sent via interrupt).

                if reply_parts:

                    # Strip <summary>...</summary> blocks (GA protocol) instead of dropping

                    # the whole message — the model often puts the summary FIRST, followed

                    # by the real answer, so startswith("<summary>") would swallow the reply.

                    final_parts: list[str] = []

                    for part in reply_parts:

                        cleaned = _SUMMARY_TAG_RE.sub("", part).strip()

                        if cleaned:

                            final_parts.append(cleaned)

                    final_text = "\n\n".join(final_parts)

                    if final_text.strip():

                        # Phase 2: 【方案N】 fan-out stays atomic per proposal; owner C2C
                        # companion chats may split into 1-3 semantic segments. Delivery
                        # runs under a per-chat lock with a cancellation token.
                        planning_state = input_data if isinstance(input_data, dict) else {}
                        batch = self._plan_final_reply(planning_state, final_text)
                        receipts = await self._deliver_reply_batch(
                            chat_id, batch, is_group=is_group
                        )
                        if user_id is not None:
                            await self._record_companion_sent(
                                user_id, msg_id, receipts, batch.logical_turn_id
                            )

                elif exit_reason == "MAX_TURNS_EXCEEDED":
                    logger.warning(
                        "QQ agent hit max_turns without a reply",
                        user_id=user_id,
                        group_id=chat_id if is_group else None,
                    )
                    await self.send_text(
                        chat_id,
                        _MAX_TURNS_FALLBACK,
                        msg_id=msg_id,
                        is_group=is_group,
                    )



            except asyncio.CancelledError:

                logger.info(f"Agent task cancelled for user {user_id}")

                # Merge cancellation is silent: the merged turn answers both messages.
                if user_id not in self._merge_cancel:
                    await self.send_text(chat_id, "⏹️ 任务已停止", is_group=is_group)

                raise



        except asyncio.CancelledError:

            raise

        except Exception:  # noqa: BLE001 — top-level stream crash guard

            logger.error("QQ agent stream error", stack_trace=traceback.format_exc())

            await self.send_text(chat_id, "❌ 运行出错,请稍后重试或输入 /new 重置", is_group=is_group)

        finally:

            if user_id is not None and self._running_tasks.get(user_id) is current_task:

                self._running_tasks.pop(user_id, None)

                await self._drain_queue(user_id)



    # --------------------------------------------------------------- lifecycle



    async def start(self) -> None:

        """Start the QQ bot with auto-reconnect (exponential backoff)."""

        self.client = _make_bot_class(self)()

        heartbeat = Heartbeat("qq", root=run_dir(Config.default().root))

        self._heartbeat = heartbeat

        self._hb_detail = {"launcher": "qq"}

        heartbeat.start(launcher="qq")

        heartbeat.beat(state="connecting", **self._hb_detail)

        beat_task = asyncio.create_task(_heartbeat_loop(heartbeat, self._hb_detail))

        delay = _RECONNECT_INITIAL

        try:

            while True:

                started_at = time.monotonic()

                try:

                    logger.info(f"QQ bot starting... {time.strftime('%m-%d %H:%M')}")

                    await self.client.start(appid=_APP_ID, secret=_APP_SECRET)

                except Exception as e:  # noqa: BLE001 — top-level reconnect guard

                    logger.exception("QQ bot error", exc=e)

                if time.monotonic() - started_at >= 60:

                    delay = _RECONNECT_INITIAL

                # Idle exit and exception path both land here: the bot is not connected

                # until on_ready fires again, so record the backoff window.

                self._hb_detail["retry_in_sec"] = delay

                heartbeat.beat(state="reconnecting", **self._hb_detail)

                logger.warning(f"QQ reconnect in {delay}s...")

                await asyncio.sleep(delay)

                delay = min(delay * 2, _RECONNECT_MAX)

        finally:

            beat_task.cancel()

            with suppress(asyncio.CancelledError):

                await beat_task

            heartbeat.stop()





# --------------------------------------------------------------------------- entry



_BIND_RETRIES: Final = 10

_BIND_RETRY_DELAY: Final = 0.3





def _ensure_single_instance(port: int = 19528) -> None:

    """Run as the sole instance: kill any stale instance, then bind the lock port.



    Binds 127.0.0.1:{port}. When binding fails, older instances of this project

    (python processes whose command line mentions start.py / WithLangGraph) are

    terminated so the newest code always wins; the bind is then retried. A process

    that is not one of ours is never killed — the launcher exits with a clear

    message instead.

    """

    global _instance_sock



    for attempt in range(_BIND_RETRIES):

        try:

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

            sock.bind(("127.0.0.1", port))

        except OSError:

            if attempt == 0:

                killed = _kill_stale_instances(exclude_pid=os.getpid())

                if not killed:

                    logger.warning(

                        f"Port {port} is held by a non-project process; refusing to kill it. "

                        "Please stop it manually first."

                    )

                    sys.exit(1)

            time.sleep(_BIND_RETRY_DELAY)

            continue

        _instance_sock = sock

        return



    logger.warning(f"Could not acquire instance port {port} after {_BIND_RETRIES} tries; giving up.")

    sys.exit(1)





def _kill_stale_instances(exclude_pid: int) -> int:

    """Terminate older instances of this project; return how many were killed.



    A process counts as ours when its command line (lower-cased) contains

    "start.py" or "withlanggraph" — this covers `python start.py` and

    `python -m gacore.frontends.qq` runs from this repo, while leaving unrelated

    python services (e.g. gacore.langTrack launched from another repo) untouched.

    """

    killed = 0

    try:

        import psutil  # noqa: PLC0415



        for proc in psutil.process_iter(["pid", "cmdline"]):

            try:

                if proc.info["pid"] == exclude_pid:

                    continue

                cmd = " ".join(proc.info["cmdline"] or []).lower()

                if "start.py" in cmd or "withlanggraph" in cmd:

                    logger.warning(f"Killing stale instance (pid={proc.info['pid']})")

                    proc.terminate()

                    killed += 1

            except (psutil.NoSuchProcess, psutil.AccessDenied):

                continue

    except Exception:  # noqa: BLE001 — psutil missing/broken: fall through

        pass

    return killed





def _redirect_log() -> None:

    """Redirect stdout/stderr to a log file if QQ_LOG_FILE is set."""

    if not _LOG_FILE:

        return

    log_dir = os.path.dirname(_LOG_FILE) or "."

    os.makedirs(log_dir, exist_ok=True)

    logf = open(_LOG_FILE, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 — intentional lifetime redirect

    sys.stdout = sys.stderr = logf

    logger.info(f"QQ process starting at {time.strftime('%Y-%m-%d %H:%M:%S')}")

    logger.info(f"QQ allow list: {'public' if _is_public() else sorted(_ALLOWED)}")





def _fix_encoding() -> None:

    """Force stdout/stderr to UTF-8 so Chinese text renders correctly on Windows terminals."""

    if sys.stdout.encoding.upper() != "UTF-8":

        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if sys.stderr.encoding.upper() != "UTF-8":

        sys.stderr.reconfigure(encoding="utf-8", errors="replace")





async def _boot() -> None:

    """Start the QQ bot with the persistent agent graph on the main loop."""

    graph = await build_config()

    logger.info("QQ frontend starting")

    try:

        await QQApp(graph).start()

    finally:

        # Stop accepting reflection checks and wait a bounded time for a running one.
        shutdown_reflection_coordinator()
        shutdown_tracing()









def main() -> None:

    """Entry point for ``python -m gacore.frontends.qq``."""

    _fix_encoding()



    if not _APP_ID or not _APP_SECRET:

        logger.error("Please set QQ_APP_ID and QQ_APP_SECRET in .env")

        sys.exit(1)



    _ensure_single_instance()

    _redirect_log()

    init_tracing(Config.default())

    asyncio.run(_boot())









async def build_config() -> CompiledStateGraph:

    """Build the agent graph (lazy singleton so imports are cheap).



    The graph is compiled with an async SQLite checkpointer (AsyncSqliteSaver)

    so conversation history survives process restarts; the connection is

    opened once and lives for the whole process until exit.

    """

    global _graph



    if _graph is None:

        db_path = Config.default().root / "data" / "gacore_chat.db"

        db_path.parent.mkdir(parents=True, exist_ok=True)

        checkpointer = AsyncSqliteSaver(
            conn=await aiosqlite.connect(str(db_path))
        )

        _graph = build_graph(cfg=Config.default(), checkpointer=checkpointer)

        logger.info(f"persistent checkpointer ready at {db_path}")



    return _graph






if __name__ == "__main__":

    main()

