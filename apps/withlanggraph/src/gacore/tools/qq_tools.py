"""QQ proactive push tool for gacore: push C2C or group messages via botpy.

Wraps ``gacore.langTrack.qq_push.send_c2c`` / ``send_group`` (the same botpy
BotHttp/BotAPI REST path the CLI script uses — never ``Client``, whose websocket
loop would hang a one-shot call) into a sync ``@tool`` the agent graph can invoke.
The async botpy call is bridged through a dedicated worker thread so it is safe
inside a running event loop (e.g. the asyncio QQ frontend).

C2C recipients default to every openid recorded in ``data/qq_known_users.json``;
``group`` switches delivery to configured groups in ``config/qq_groups.json``.
Tests replace the module-level ``_default_send`` / ``_default_group_send`` fakes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final, Literal, NotRequired, TypedDict

from langchain_core.tools import tool

from gacore.jsonl_logger import get_logger
from gacore.langTrack.qq_push import (
    load_known_users,
    resolve_group_openid,
    send_c2c,
    send_group,
)

logger = get_logger("tools.qq_tools")

_PUSH_TIMEOUT_S: Final = 90

# P2 output-side guard (design doc §5.5 "工具侧再校验一次"): QQ private-message
# reading is best under ~200 chars; anything longer is truncated before delivery.
_PUSH_MAX_CHARS: Final = 200

# Tool-layer recipient pinning (V1 stabilization gap 2): a proactive run may only
# push to the owner openid the code chose. ``None`` means "unpinned" (CLI usage keeps
# the historical all-known-users behaviour); a frozenset restricts the tool hard.
_PINNED_RECIPIENTS: ContextVar[frozenset[str] | None] = ContextVar(
    "qq_push_pinned_recipients", default=None
)
_PINNED_GROUPS: ContextVar[frozenset[str] | None] = ContextVar(
    "qq_push_pinned_groups", default=None
)

_EXECUTOR: ThreadPoolExecutor | None = None


@contextmanager
def pin_recipients(
    openids: tuple[str, ...] | list[str] = (),
    groups: tuple[str, ...] | list[str] = (),
) -> Iterator[None]:
    """Restrict ``qq_push`` to the given private/group targets for this context."""
    token = _PINNED_RECIPIENTS.set(frozenset(o for o in openids if o))
    group_token = _PINNED_GROUPS.set(frozenset(g for g in groups if g))
    try:
        yield
    finally:
        _PINNED_RECIPIENTS.reset(token)
        _PINNED_GROUPS.reset(group_token)


class QqPushResult(TypedDict):
    """Successful push: how many recipients got it, who, and the platform message ids.

    ``truncated`` (audit L-1) is only set when the over-length message was cut to
    ``_PUSH_MAX_CHARS`` before delivery — a signal the caller can surface to the user
    (e.g. "消息被截断，全文见报告") instead of silently losing the tail.
    """

    status: Literal["sent"]
    ok: int
    to: list[str]
    failures: list[str]
    ids: dict[str, str]
    actual_message: str
    truncated: NotRequired[bool]


class QqPushError(TypedDict):
    """Failed push: machine-readable tag, human message and the intended recipients."""

    error: str
    message: str
    to: list[str]


def _executor() -> ThreadPoolExecutor:
    """Module-level single worker thread; safe to reuse across tool calls."""
    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qq-push")
    return _EXECUTOR


def _run_async(coro_factory: Callable[[], Awaitable[dict]]) -> dict:
    """Run an async botpy call in a worker thread; returns a dict, never raises."""
    def worker() -> dict:
        return asyncio.run(coro_factory())

    future = _executor().submit(worker)
    try:
        return future.result(timeout=_PUSH_TIMEOUT_S)
    except FutureTimeoutError:
        logger.warning("qq_push timed out", timeout=_PUSH_TIMEOUT_S)
        return {"error": "timeout", "message": f"推送超时（>{_PUSH_TIMEOUT_S}s）"}
    except Exception as exc:  # noqa: BLE001 — tools never raise
        logger.error(
            "qq_push bridge failed",
            error_type=type(exc).__name__,
            stack_trace=str(exc),
        )
        return {"error": "bridge_failed", "message": str(exc)}


def _default_send(content: str, targets: list[str], sandbox: bool) -> dict:
    """Real sender: botpy REST over a worker-thread event loop."""
    return _run_async(lambda: send_c2c(content, targets, sandbox))


def _default_group_send(content: str, targets: list[str], sandbox: bool) -> dict:
    """Real group sender: botpy REST over a worker-thread event loop."""
    return _run_async(lambda: send_group(content, targets, sandbox))


def _format_push_result(
    result: dict,
    targets: list[str],
    message: str,
    truncated: bool,
    *,
    channel: str,
) -> QqPushResult | QqPushError:
    """Normalize a sender result into the tool's structured success/error shape."""
    if not isinstance(result, dict):
        result = {"error": "bad_result", "message": f"发送函数返回异常: {result!r}"}
    if result.get("error"):
        return QqPushError(
            error=str(result["error"]),
            message=str(result.get("message", "")),
            to=targets,
        )

    ok = int(result.get("ok", 0))
    failures = [str(x) for x in (result.get("failures") or [])]
    ids = {str(k): str(v) for k, v in (result.get("ids") or {}).items()}
    if ok == 0:
        errs = result.get("errors") or {}
        detail = "；".join(f"{o}: {errs[o]}" for o in failures) or "unknown"
        return QqPushError(
            error="all_failed",
            message=f"全部 {len(targets)} 个目标推送失败：{detail}",
            to=targets,
        )

    delivered = [o for o in targets if o not in failures]
    logger.info(
        "qq_push sent",
        ok=ok,
        failures=failures,
        truncated=truncated,
        channel=channel,
    )
    if truncated:
        return QqPushResult(
            status="sent",
            ok=ok,
            to=delivered,
            failures=failures,
            ids=ids,
            actual_message=message,
            truncated=True,
        )
    return QqPushResult(
        status="sent",
        ok=ok,
        to=delivered,
        failures=failures,
        ids=ids,
        actual_message=message,
    )


@tool
def qq_push(
    message: str,
    to: str | None = None,
    group: str | None = None,
) -> QqPushResult | QqPushError:
    """主动推送一条 QQ 消息：可发私聊给主人，或发到已配置的 QQ 群。

    用于把 langTrack 画像报告、日程/事项提醒等内容主动发给主人，或在群里主动发言。
    - message: 要推送的消息正文（最多 200 字）。
    - to: 可选，私聊 openid 列表（逗号分隔）；通常留空 = 推给主人。
    - group: 可选，QQ 群号或 group_openid（逗号分隔）。填了它就走群消息；群号需先在
      config/qq_groups.json 配置（当前已配置 691127986）。群消息所有成员可见，不要发
      私密内容；不填 group 时保持原私聊行为。
    返回结构化结果（status=sent 时含各目标 message id），失败返回 error dict，不抛异常。
    QQ_APP_ID / QQ_APP_SECRET 未配置、botpy 未安装或群未配置时返回 error。注意 QQ
    平台对主动消息有频控/策略限制，不要频繁调用，一次主动任务最多调用一次。
    """
    # P2 output-side guard: truncate over-length messages before delivery so the
    # proactive greeting stays ≤200 chars even if the LLM ignores the prompt rule.
    # Audit L-1: the truncation is reported back via ``truncated=True`` on success so
    # callers can tell the user the message was cut instead of failing silently.
    message = (message or "").strip()
    truncated = False
    if len(message) > _PUSH_MAX_CHARS:
        logger.warning(
            "qq_push message truncated",
            before=len(message),
            max_chars=_PUSH_MAX_CHARS,
        )
        message = message[:_PUSH_MAX_CHARS]
        truncated = True

    group_tokens = [x.strip() for x in (group or "").split(",") if x.strip()]
    if group_tokens:
        resolved: list[str] = []
        unknown: list[str] = []
        for token in group_tokens:
            openid = resolve_group_openid(token)
            if openid:
                if openid not in resolved:
                    resolved.append(openid)
            else:
                unknown.append(token)
        if unknown:
            return QqPushError(
                error="unknown_group",
                message=(
                    "未配置的 QQ 群：" + "、".join(unknown)
                    + "（请先在 config/qq_groups.json 中配置群号与 group_openid）"
                ),
                to=unknown,
            )
        pinned_groups = _PINNED_GROUPS.get()
        if pinned_groups is not None and not pinned_groups:
            return QqPushError(
                error="no_recipients",
                message="当前上下文没有允许的群收件人",
                to=[],
            )
        if pinned_groups is not None:
            disallowed = [gid for gid in resolved if gid not in pinned_groups]
            if disallowed:
                logger.warning("qq_push group rejected by pin", targets=disallowed)
                return QqPushError(
                    error="recipient_not_allowed",
                    message="本次只能推送给指定的 QQ 群，不能推送到其他群",
                    to=disallowed,
                )
        result = _default_group_send(message, resolved, False)
        return _format_push_result(
            result, resolved, message, truncated, channel="group"
        )

    targets = [x.strip() for x in (to or "").split(",") if x.strip()]
    pinned = _PINNED_RECIPIENTS.get()
    if pinned is not None and not pinned:
        return QqPushError(
            error="no_recipients",
            message="当前上下文没有允许的收件人",
            to=[],
        )
    if not targets:
        targets = sorted(pinned) if pinned is not None else list(load_known_users().keys())
    if pinned is not None:
        disallowed = [target for target in targets if target not in pinned]
        if disallowed:
            logger.warning("qq_push recipient rejected by pin", targets=disallowed)
            return QqPushError(
                error="recipient_not_allowed",
                message="本次只能推送给固定的主人 openid，不能指定其他收件人",
                to=disallowed,
            )
    if not targets:
        return QqPushError(
            error="no_recipients",
            message="没有已知 QQ 用户——主人先给机器人发一条私聊即可记录 openid",
            to=[],
        )

    result = _default_send(message, targets, False)
    return _format_push_result(result, targets, message, truncated, channel="c2c")
