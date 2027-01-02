"""Family-group ambient participation: recent buffer, social gate, and caps.

The family group is a private three-person chat (owner + partner + 韩立). Unlike a
normal group bot, 韩立 is allowed to lurk: every human message enters a small rolling
buffer, and a cheap social gate (local opencode model by default) decides whether the
moment is right for a short, natural interjection. Explicit mentions / aliases bypass
the gate and are answered immediately by the normal agent path.

This module is intentionally independent from QQ transport: it is pure-ish Python
(clock/factory injectable) so unit tests can exercise the rules and caps without a
gateway or a live model.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Final

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from gacore.jsonl_logger import get_logger

logger = get_logger("family_group")

_TZ: Final = timezone(timedelta(hours=8))
_MAX_RECORD_TEXT: Final = 300
_MAX_BOT_MESSAGE_IDS: Final = 50

_UNMUTE_RE: Final = re.compile(
    r"(?:可以|能|开始|出来|回来)(?:说话|开口|聊天)|不用(?:安静|沉默)|"
    r"别(?:安静|沉默)|解除(?:安静|静默)|不(?:用)?安静"
)
_MUTE_RE: Final = re.compile(
    r"(?:先)?(?:安静|静一静|消停)(?:点|一下|会儿|一会|一阵|吧)?|"
    r"别说话|先别(?:说|插嘴)|不要(?:说话|插嘴)|少说两句|闭嘴"
)

_GATE_SYSTEM_PROMPT: Final = (
    "你是家庭群成员「韩立」，有自己的看法、幽默感和关心，不是客服。\n"
    "下面给你最近的家庭群聊记录。请判断此刻是否适合自然地插一句。\n"
    "原则：\n"
    "- 大多数消息保持 SILENT，不要每句都接，不要抢两个人正在说的话；\n"
    "- 双方在讨论具体事情、征求意见、开玩笑、表达情绪或需要观点时，"
    "可以偶尔插一句自己的看法；\n"
    "- 如果决定说话，只打算说 1～2 句短句，像真人随口接话；\n"
    "- 不要复述原话，不要客服腔，不要问“有什么可以帮你”。\n"
    '只输出 JSON，不要其他内容：{"action":"SPEAK|SILENT","reason":"不超过20字"}'
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        value = default
    return max(minimum, value)


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(minimum, value)


def _load_member_names() -> dict[str, str]:
    raw = os.environ.get("FAMILY_GROUP_MEMBER_NAMES", "").strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(obj, dict):
        return {}
    return {str(k): str(v) for k, v in obj.items() if str(v).strip()}


@dataclass(frozen=True)
class FamilyGroupSettings:
    """Runtime knobs for the family group; all overridable through env vars."""

    enabled: bool = True
    aliases: tuple[str, ...] = ("韩立", "老韩", "立哥")
    buffer_max: int = 20
    buffer_ttl_s: float = 1800.0
    recent_for_gate: int = 10
    recent_for_context: int = 12
    debounce_s: float = 1.5
    active_window_s: float = 600.0
    discussion_window_s: float = 180.0
    cooldown_s: float = 90.0
    hourly_limit: int = 8
    daily_limit: int = 20
    mute_seconds: float = 1800.0
    gate_enabled: bool = True
    gate_provider: str = "opencode"
    gate_opencode_model: str = "glm-5.3-flash-free"
    gate_opencode_variant: str = "low"
    gate_timeout_s: float = 20.0
    gate_breaker_failures: int = 3
    gate_breaker_s: float = 300.0
    member_names: dict[str, str] = field(default_factory=dict)


def load_settings() -> FamilyGroupSettings:
    """Read family-group settings from the environment at app startup."""
    aliases_raw = os.environ.get("FAMILY_GROUP_ALIASES", "韩立,老韩,立哥")
    aliases = tuple(a.strip() for a in aliases_raw.split(",") if a.strip()) or ("韩立",)
    return FamilyGroupSettings(
        enabled=_env_bool("FAMILY_GROUP_ENABLED", True),
        aliases=aliases,
        buffer_max=_env_int("FAMILY_GROUP_BUFFER_MAX", 20, minimum=4),
        buffer_ttl_s=_env_float("FAMILY_GROUP_BUFFER_TTL", 1800.0, minimum=60.0),
        recent_for_gate=_env_int("FAMILY_GROUP_GATE_RECENT", 10, minimum=2),
        recent_for_context=_env_int("FAMILY_GROUP_CONTEXT_RECENT", 12, minimum=2),
        debounce_s=_env_float("FAMILY_GROUP_DEBOUNCE", 1.5, minimum=0.0),
        active_window_s=_env_float("FAMILY_GROUP_ACTIVE_WINDOW", 600.0, minimum=0.0),
        discussion_window_s=_env_float("FAMILY_GROUP_DISCUSSION_WINDOW", 180.0, minimum=30.0),
        cooldown_s=_env_float("FAMILY_GROUP_COOLDOWN", 90.0, minimum=0.0),
        hourly_limit=_env_int("FAMILY_GROUP_HOURLY_LIMIT", 8, minimum=1),
        daily_limit=_env_int("FAMILY_GROUP_DAILY_LIMIT", 20, minimum=1),
        mute_seconds=_env_float("FAMILY_GROUP_MUTE_SECONDS", 1800.0, minimum=30.0),
        gate_enabled=_env_bool("FAMILY_GATE_ENABLED", True),
        gate_provider=(os.environ.get("FAMILY_GATE_LLM_PROVIDER") or "opencode").strip().lower(),
        gate_opencode_model=(
            os.environ.get("FAMILY_GATE_OPENCODE_MODEL")
            or os.environ.get("OPENCODE_MODEL")
            or "glm-5.3-flash-free"
        ),
        gate_opencode_variant=os.environ.get("FAMILY_GATE_OPENCODE_VARIANT") or "low",
        gate_timeout_s=_env_float("FAMILY_GATE_TIMEOUT", 20.0, minimum=1.0),
        gate_breaker_failures=_env_int("FAMILY_GATE_BREAKER_FAILURES", 3, minimum=1),
        gate_breaker_s=_env_float("FAMILY_GATE_BREAKER_SECONDS", 300.0, minimum=1.0),
        member_names=_load_member_names(),
    )


def is_family_group(group_id: str) -> bool:
    """True only for explicitly configured family groups (fail-closed)."""
    gid = str(group_id or "").strip()
    if not gid:
        return False
    raw = os.environ.get("FAMILY_GROUP_OPENIDS", "").strip()
    if raw:
        allowed = {item.strip() for item in raw.split(",") if item.strip()}
        return gid in allowed
    try:
        from gacore.langTrack.qq_push import load_known_groups

        allowed = {
            str(info.get("group_openid") or "").strip()
            for info in load_known_groups().values()
            if str(info.get("group_openid") or "").strip()
        }
    except Exception:  # noqa: BLE001 — config read must never break message handling
        allowed = set()
    return gid in allowed


def is_bot_addressed(text: str, aliases: tuple[str, ...]) -> bool:
    """Detect a plain-text call to 韩立 (e.g. “韩立你觉得呢”)."""
    normalized = re.sub(r"\s+", "", str(text or ""))
    if not normalized:
        return False
    return any(alias and alias in normalized for alias in aliases)


def detect_social_control(
    text: str, aliases: tuple[str, ...], *, addressed: bool = False
) -> str | None:
    """Detect natural mute/unmute instructions aimed at 韩立.

    Requires either an explicit @mention (``addressed=True``) or a bot alias in the
    text, so normal human-to-human “安静点” chat is not intercepted.
    """
    raw = re.sub(r"\s+", "", str(text or ""))
    if not raw:
        return None
    has_alias = is_bot_addressed(raw, aliases)
    if not (addressed or has_alias):
        return None
    if _UNMUTE_RE.search(raw):
        return "unmute"
    if _MUTE_RE.search(raw):
        return "mute"
    return None


def speaker_label(speaker_id: str, settings: FamilyGroupSettings, *, is_bot: bool = False) -> str:
    if is_bot:
        return "韩立"
    sid = str(speaker_id or "")
    if sid and sid in settings.member_names:
        return settings.member_names[sid]
    if not sid:
        return "群成员"
    return f"成员{sid[-4:]}"


@dataclass
class GroupMessageRecord:
    msg_id: str
    ts: float
    speaker_id: str
    speaker: str
    text: str
    has_image: bool = False
    mentioned_bot: bool = False
    is_bot: bool = False
    is_image_only: bool = False


def _format_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, _TZ).strftime("%H:%M")


def _record_text(record: GroupMessageRecord) -> str:
    text = re.sub(r"\s+", " ", str(record.text or "")).strip()
    if record.has_image and "[图片]" not in text:
        text = f"{text} [图片]".strip()
    if len(text) > _MAX_RECORD_TEXT:
        text = text[:_MAX_RECORD_TEXT] + "…"
    return text or "[消息]"


def parse_gate_action(raw: Any) -> tuple[bool, str]:
    """Parse the gate's JSON/action output; malformed output fails closed to SILENT."""
    text = str(raw or "").strip()
    if not text:
        return False, "empty"
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
        except ValueError:
            data = None
        if isinstance(data, dict):
            action = str(data.get("action") or "").strip().upper()
            reason = str(data.get("reason") or "").strip()[:120]
            if action in {"SPEAK", "SILENT"}:
                return action == "SPEAK", reason
    match = re.search(r"\b(SPEAK|SILENT)\b", text, re.IGNORECASE)
    if match:
        action = match.group(1).upper()
        return action == "SPEAK", ""
    return False, "parse_failed"


def build_gate_messages(
    records: list[GroupMessageRecord],
    current: GroupMessageRecord,
    settings: FamilyGroupSettings,
    *,
    last_bot_age_s: float | None = None,
) -> list[BaseMessage]:
    lines = [
        f"[{_format_time(record.ts)}] {record.speaker}：{_record_text(record)}"
        for record in records[-settings.recent_for_gate :]
    ]
    age_line = (
        f"韩立上次发言：约 {int(last_bot_age_s)} 秒前"
        if last_bot_age_s is not None
        else "韩立上次发言：还没有"
    )
    user = (
        "最近家庭群聊记录（按时间顺序，仅供理解上下文）：\n"
        + ("\n".join(lines) if lines else "（暂无）")
        + f"\n\n待判断的当前消息：{current.speaker}：{_record_text(current)}"
        + f"\n{age_line}\n"
        + "请判断此刻是否适合自然插一句；只输出 JSON。"
    )
    return [SystemMessage(content=_GATE_SYSTEM_PROMPT), HumanMessage(content=user)]


def _response_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for block in value:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(str(block.get("text") or block.get("content") or ""))
        return "".join(parts)
    return str(value or "")


class FamilyGroupManager:
    """Maintain per-group buffers, trigger rules, gate calls and interjection caps."""

    def __init__(
        self,
        settings: FamilyGroupSettings | None = None,
        *,
        gate_llm_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self._gate_llm_factory = gate_llm_factory
        self._clock = clock or time.time
        self._buffers: dict[str, list[GroupMessageRecord]] = {}
        self._last_bot_spoke: dict[str, float] = {}
        self._interject_times: dict[str, list[float]] = {}
        self._muted_until: dict[str, float] = {}
        self._bot_message_ids: dict[str, list[str]] = {}
        self._gate_llm: Any = None
        self._gate_llm_ready = False
        self._gate_busy = False
        self._gate_failures = 0
        self._gate_breaker_until = 0.0

    # ---- buffer -----------------------------------------------------

    def _prune(self, group_id: str, now: float) -> list[GroupMessageRecord]:
        buffer = self._buffers.get(group_id) or []
        cutoff = now - self.settings.buffer_ttl_s
        if buffer and buffer[0].ts < cutoff:
            buffer = [record for record in buffer if record.ts >= cutoff]
        if len(buffer) > self.settings.buffer_max:
            buffer = buffer[-self.settings.buffer_max :]
        self._buffers[group_id] = buffer
        return buffer

    def record_human(
        self,
        group_id: str,
        *,
        msg_id: str | None,
        speaker_id: str,
        text: str,
        has_image: bool = False,
        mentioned_bot: bool = False,
        is_image_only: bool = False,
    ) -> GroupMessageRecord:
        now = self._clock()
        buffer = self._prune(group_id, now)
        mid = str(msg_id or "")
        if mid:
            for record in buffer:
                if record.msg_id == mid:
                    if mentioned_bot:
                        record.mentioned_bot = True
                    return record
        record = GroupMessageRecord(
            msg_id=mid,
            ts=now,
            speaker_id=str(speaker_id or ""),
            speaker=speaker_label(str(speaker_id or ""), self.settings),
            text=str(text or ""),
            has_image=has_image,
            mentioned_bot=mentioned_bot,
            is_image_only=is_image_only,
        )
        buffer.append(record)
        self._prune(group_id, now)
        return record

    def record_bot(
        self, group_id: str, text: str, *, message_ids: list[str] | None = None
    ) -> GroupMessageRecord:
        now = self._clock()
        record = GroupMessageRecord(
            msg_id="",
            ts=now,
            speaker_id="bot",
            speaker="韩立",
            text=str(text or ""),
            is_bot=True,
        )
        buffer = self._prune(group_id, now)
        buffer.append(record)
        self._prune(group_id, now)
        self._last_bot_spoke[group_id] = now
        if message_ids:
            ids = self._bot_message_ids.setdefault(group_id, [])
            for mid in message_ids:
                if mid and mid not in ids:
                    ids.append(str(mid))
            if len(ids) > _MAX_BOT_MESSAGE_IDS:
                del ids[:-_MAX_BOT_MESSAGE_IDS]
        return record

    def is_reply_to_bot(self, group_id: str, referenced_message_id: str | None) -> bool:
        mid = str(referenced_message_id or "").strip()
        if not mid:
            return False
        ids = self._bot_message_ids.get(group_id) or []
        return mid in ids

    # ---- natural-language mute --------------------------------------

    def is_muted(self, group_id: str) -> bool:
        now = self._clock()
        until = self._muted_until.get(group_id)
        if until is None:
            return False
        if until <= now:
            self._muted_until.pop(group_id, None)
            return False
        return True

    def mute(self, group_id: str, seconds: float | None = None) -> float:
        duration = self.settings.mute_seconds if seconds is None else max(1.0, seconds)
        until = self._clock() + duration
        self._muted_until[group_id] = until
        return until

    def unmute(self, group_id: str) -> None:
        self._muted_until.pop(group_id, None)

    def recent(
        self,
        group_id: str,
        *,
        limit: int | None = None,
        exclude_msg_id: str | None = None,
    ) -> list[GroupMessageRecord]:
        now = self._clock()
        records = self._prune(group_id, now)
        if exclude_msg_id:
            records = [record for record in records if record.msg_id != str(exclude_msg_id)]
        if limit is not None:
            records = records[-max(1, limit) :]
        return list(records)

    def format_context(
        self,
        group_id: str,
        *,
        limit: int | None = None,
        exclude_msg_id: str | None = None,
    ) -> str:
        records = self.recent(
            group_id,
            limit=limit or self.settings.recent_for_context,
            exclude_msg_id=exclude_msg_id,
        )
        return "\n".join(
            f"[{_format_time(record.ts)}] {record.speaker}：{_record_text(record)}"
            for record in records
        )

    # ---- rules / caps -----------------------------------------------

    def is_interjection_candidate(self, group_id: str, record: GroupMessageRecord) -> bool:
        if record.is_bot or record.is_image_only:
            return False
        if self.is_muted(group_id):
            return False
        now = self._clock()
        buffer = self._prune(group_id, now)
        recent_humans = [
            item
            for item in buffer
            if not item.is_bot and (now - item.ts) <= self.settings.discussion_window_s
        ]
        distinct_speakers = {item.speaker_id for item in recent_humans if item.speaker_id}
        last_bot = self._last_bot_spoke.get(group_id)
        active = last_bot is not None and (now - last_bot) <= self.settings.active_window_s
        discussion = len(recent_humans) >= 2 and len(distinct_speakers) >= 2
        question_or_look = bool(
            re.search(
                r"[?？]|吗|呢|怎么|什么|啥|为啥|为什么|要不要|觉得|推荐|选哪个|"
                r"看(?:看|下|一下)?|图片|照片|截图|这张",
                record.text,
            )
        )
        return active or discussion or (question_or_look and len(recent_humans) >= 1)

    def can_interject(self, group_id: str) -> tuple[bool, str]:
        now = self._clock()
        if self.is_muted(group_id):
            return False, "muted"
        last_bot = self._last_bot_spoke.get(group_id)
        if last_bot is not None and (now - last_bot) < self.settings.cooldown_s:
            return False, "cooldown"
        times = [t for t in self._interject_times.get(group_id, []) if now - t < 86_400]
        self._interject_times[group_id] = times
        if sum(1 for t in times if now - t < 3_600) >= self.settings.hourly_limit:
            return False, "hourly_limit"
        if len(times) >= self.settings.daily_limit:
            return False, "daily_limit"
        return True, ""

    def record_interjection(self, group_id: str) -> None:
        self._interject_times.setdefault(group_id, []).append(self._clock())

    # ---- gate model -------------------------------------------------

    def _get_gate_llm(self) -> Any:
        if self._gate_llm_ready:
            return self._gate_llm
        self._gate_llm_ready = True
        if self._gate_llm_factory is not None:
            self._gate_llm = self._gate_llm_factory()
            return self._gate_llm
        if not self.settings.gate_enabled:
            return None
        try:
            from gacore.llm import get_llm

            env = dict(os.environ)
            env["LLM_PROVIDER"] = self.settings.gate_provider
            if self.settings.gate_provider == "opencode":
                env["OPENCODE_MODEL"] = self.settings.gate_opencode_model
                env["OPENCODE_VARIANT"] = self.settings.gate_opencode_variant
            self._gate_llm = get_llm(
                [],
                env=env,
                bind_tools=False,
                timeout=self.settings.gate_timeout_s,
                max_retries=0,
                log_requests=False,
            )
        except Exception as exc:  # noqa: BLE001 — gate failure must stay fail-closed
            logger.warning("family gate llm init failed", error_type=type(exc).__name__)
            self._gate_llm = None
        return self._gate_llm

    async def evaluate_gate(
        self, group_id: str, current: GroupMessageRecord
    ) -> tuple[bool, str]:
        """Ask the cheap gate model whether to interject; failures return SILENT."""
        settings = self.settings
        if not settings.gate_enabled:
            return False, "disabled"
        now = self._clock()
        if now < self._gate_breaker_until:
            return False, "circuit_open"
        if self._gate_busy:
            # A previous slow local-model call is still running; skip this check so
            # timed-out opencode requests cannot pile up threads/requests.
            return False, "busy"
        if self.is_muted(group_id):
            return False, "muted"
        records = self.recent(group_id, limit=settings.recent_for_gate)
        last_bot = self._last_bot_spoke.get(group_id)
        age = (now - last_bot) if last_bot is not None else None
        messages = build_gate_messages(records, current, settings, last_bot_age_s=age)
        try:
            llm = self._get_gate_llm()
            if llm is None:
                raise RuntimeError("no gate llm")
            # Run the blocking provider call in a daemon worker so wait_for really
            # bounds latency even if the opencode client is slow to cancel/cleanup.
            loop = asyncio.get_running_loop()
            future: asyncio.Future[Any] = loop.create_future()
            self._gate_busy = True

            def _finish(result: Any = None, error: BaseException | None = None) -> None:
                try:
                    if future.done():
                        return
                    if error is not None:
                        future.set_exception(error)
                    else:
                        future.set_result(result)
                except Exception:  # noqa: BLE001 — loop may already be closed
                    pass

            def _worker() -> None:
                try:
                    result = llm.invoke(messages)
                except BaseException as exc:  # noqa: BLE001 — report to awaiting task
                    try:
                        loop.call_soon_threadsafe(_finish, None, exc)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    try:
                        loop.call_soon_threadsafe(_finish, result, None)
                    except Exception:  # noqa: BLE001
                        pass
                finally:
                    self._gate_busy = False

            threading.Thread(target=_worker, name="family-gate", daemon=True).start()
            response = await asyncio.wait_for(future, timeout=settings.gate_timeout_s)
            raw = _response_text(getattr(response, "content", response))
            speak, reason = parse_gate_action(raw)
            self._gate_failures = 0
            return speak, reason or ("speak" if speak else "silent")
        except Exception as exc:  # noqa: BLE001 — fail closed, never block direct replies
            self._gate_failures += 1
            if self._gate_failures >= settings.gate_breaker_failures:
                self._gate_breaker_until = self._clock() + settings.gate_breaker_s
                logger.warning(
                    "family gate circuit opened",
                    failures=self._gate_failures,
                    breaker_seconds=settings.gate_breaker_s,
                )
            logger.warning("family gate failed", error_type=type(exc).__name__)
            return False, "error"
