"""Bilibili watch-history tool for gacore: fetch the logged-in user's Bilibili viewing history.

Wraps the `bili` CLI (pip package ``bili-cli``, entry point ``bili``) that the
GenericAgent project already relies on for Bilibili automation. Requires an
authenticated session — run ``bili login`` once (QR code scan) on this machine;
the credential is persisted locally and validated on each call.

Two subcommands are used, both with ``--json`` so parsing stays dependency-free
via the stdlib ``json`` module:

- ``bili status --json``  -> account name + authenticated flag
- ``bili history -n N -p P --json`` -> the watch history entries

Known pitfall preserved from GA: on Windows the CLI help/errors crash with
``UnicodeEncodeError: 'gbk' codec`` when emoji hit the console, so
``PYTHONIOENCODING=utf-8`` is forced into the subprocess environment.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Final, TypedDict

from langchain_core.tools import tool

from gacore.jsonl_logger import get_logger

logger = get_logger("tools.bili_history")

_MIN_LIMIT: Final = 1
_MAX_LIMIT: Final = 100
_TIMEOUT_SECONDS: Final = 60

_ENV: Final = {**os.environ, "PYTHONIOENCODING": "utf-8"}


class BiliHistoryEntry(TypedDict):
    """One watched video from the history feed."""

    bvid: str
    title: str
    author: str
    viewed_at: str  # ISO 8601 本地时间
    video_duration_seconds: int | None  # 视频本身总时长（秒）
    progress_seconds: int | None  # 已观看秒数
    progress_percent: float | None  # 已观看进度百分比
    finished: bool  # 是否看完（>=90% 或剩余 <=30 秒）
    meaningful: bool  # 是否有效观看（>=30 秒或 >=5%）


class BiliHistoryResult(TypedDict):
    """Successful fetch: entries, pagination info and the authenticated account."""

    entries: list[BiliHistoryEntry]
    total: int
    page: int
    account: str | None  # 当前登录的 Bilibili 账号名
    uid: str | None


class BiliHistoryError(TypedDict):
    """Failed fetch: machine-readable error tag, message and optional detail."""

    error: str
    message: str
    detail: str | None


def _find_bili() -> str | None:
    """Locate the `bili` executable on PATH."""
    return shutil.which("bili")


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the bili CLI with UTF-8 forced to dodge the Windows GBK console bug."""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_SECONDS,
        env=_ENV,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,  # callers inspect returncode / JSON payload
    )


def _load_json(stdout: str) -> dict | None:
    """Parse CLI stdout as JSON, returning None on any decode failure."""
    try:
        data = json.loads(stdout)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _int_or_none(value: object) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _float_or_none(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _progress_flags(progress: int | None, duration: int | None) -> tuple[float | None, bool, bool]:
    if progress is None:
        return None, False, False
    pct = None
    if duration and duration > 0:
        pct = round(progress / duration * 100, 1)
        finished = progress / duration >= 0.9 or duration - progress <= 30
        meaningful = progress >= 30 or progress / duration >= 0.05
    else:
        finished = False
        meaningful = progress >= 30
    return pct, finished, meaningful


def _fetch_one_duration(bili: str, bvid: str) -> int | None:
    """Fetch the video_duration_seconds for a single video via ``bili video --json``.

    Returns None when the CLI call fails (timeout, bad json, missing field, etc.).
    """
    try:
        proc = _run_cli([bili, "video", bvid, "--json"])
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    data = _load_json(proc.stdout)
    if data is None:
        return None
    video = (data.get("data") or {}).get("video")
    if not isinstance(video, dict):
        return None
    ds = video.get("duration_seconds")
    return int(ds) if isinstance(ds, (int, float)) else None


@tool
def bili_history(limit: int = 30, page: int = 1, include_duration: bool = False) -> BiliHistoryResult | BiliHistoryError:
    """获取当前登录 Bilibili 账号的观看历史记录（最近看过的视频列表）。

    需要本机已通过 `bili login` 扫码登录过 Bilibili（登录态持久保存在本地）。
    返回最近观看的视频条目：BV 号、标题、UP 主、观看时间、视频总时长、
    已观看秒数/百分比，以及「是否看完 / 是否有效观看」标记，按观看时间倒序排列。
    当需要了解用户最近在 B 站看了什么、复盘观看行为（区分点开就关 vs 真看完）时使用。

    Args:
        limit: 返回条数，1-100，默认 30。
        page: 页码，默认 1。
        include_duration: 兼容旧参数。现在 history 接口已直接返回视频总时长，
            默认无需额外调用；若同一条记录缺失总时长且该参数为 True，才回退调用
            ``bili video`` 补充。

    Returns:
        成功: {"entries": [{"bvid","title","author","viewed_at","video_duration_seconds",
               "progress_seconds","progress_percent","finished","meaningful"}...],
               "total": n, "page": p, "account": "账号名", "uid": "uid"}
        失败: {"error": "错误标签", "message": "说明", "detail": 详细或 null}
    """
    if limit < _MIN_LIMIT or limit > _MAX_LIMIT:
        return BiliHistoryError(
            error="invalid_limit",
            message=f"limit must be between {_MIN_LIMIT} and {_MAX_LIMIT}, got {limit}",
            detail=None,
        )
    if page < 1:
        return BiliHistoryError(
            error="invalid_page",
            message=f"page must be >= 1, got {page}",
            detail=None,
        )

    bili = _find_bili()
    if bili is None:
        return BiliHistoryError(
            error="bili_not_found",
            message="bili CLI not found on PATH. Install it with `pip install bili-cli` "
            "then run `bili login` once to authenticate.",
            detail=None,
        )

    # 登录状态 + 账号名
    account: str | None = None
    uid: str | None = None
    try:
        status = _run_cli([bili, "status", "--json"])
        status_data = _load_json(status.stdout)
        if status_data and status_data.get("ok"):
            sdata = status_data.get("data") or {}
            if not sdata.get("authenticated"):
                return BiliHistoryError(
                    error="not_authenticated",
                    message="Bilibili 未登录或登录态已失效，请先运行 `bili login` 扫码登录。",
                    detail="authenticated=false from `bili status`",
                )
            user = sdata.get("user") or {}
            account = user.get("name") or user.get("username")
            uid = user.get("id")
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.error(
            "bili_history: status check failed",
            error_type=type(exc).__name__,
            stack_trace=str(exc),
        )
        return BiliHistoryError(error="status_failed", message=f"bili status failed: {exc}", detail=None)

    # 拉取观看历史
    try:
        proc = _run_cli([bili, "history", "-n", str(limit), "-p", str(page), "--json"])
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.error(
            "bili_history: history call failed",
            error_type=type(exc).__name__,
            stack_trace=str(exc),
        )
        return BiliHistoryError(error="history_failed", message=f"bili history failed: {exc}", detail=None)

    if proc.returncode != 0:
        return BiliHistoryError(
            error="history_failed",
            message=f"bili history exited with code {proc.returncode}",
            detail=(proc.stderr or proc.stdout)[-500:] or None,
        )

    data = _load_json(proc.stdout)
    if data is None or not data.get("ok"):
        return BiliHistoryError(
            error="bad_response",
            message="bili history returned an unparseable or error response",
            detail=proc.stdout[:500] or None,
        )

    d = data.get("data") or {}
    items = d.get("items") or []
    entries: list[BiliHistoryEntry] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        duration = _int_or_none(it.get("duration_seconds"))
        progress = _int_or_none(it.get("progress_seconds"))
        pct = _float_or_none(it.get("progress_percent"))
        pct, finished, meaningful = _progress_flags(progress, duration)
        if pct is None:
            pct = _float_or_none(it.get("progress_percent"))
        entries.append(
            BiliHistoryEntry(
                bvid=str(it.get("bvid") or it.get("id") or ""),
                title=str(it.get("title") or ""),
                author=str(it.get("author") or ""),
                viewed_at=str(it.get("viewed_at") or ""),
                video_duration_seconds=duration,
                progress_seconds=progress,
                progress_percent=pct,
                finished=finished,
                meaningful=meaningful,
            )
        )
    total = int(d.get("count") or len(entries))
    got_page = int(d.get("page") or page)

    # 兼容旧行为：仅当记录缺少总时长且 include_duration=True 时才逐条回退调用 bili video
    if include_duration and entries:
        missing = [e for e in entries if e["video_duration_seconds"] in (None, 0) and e["bvid"]]
        if missing:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = {pool.submit(_fetch_one_duration, bili, e["bvid"]): e for e in missing}
                for future in as_completed(futures):
                    entry = futures[future]
                    try:
                        dur = future.result()
                    except Exception:
                        dur = None
                    if dur is not None:
                        entry["video_duration_seconds"] = dur
                        pct, finished, meaningful = _progress_flags(
                            entry["progress_seconds"], dur
                        )
                        if pct is not None:
                            entry["progress_percent"] = pct
                        entry["finished"] = finished
                        entry["meaningful"] = meaningful

    logger.info("bili_history success", total=total, page=got_page, account=account, uid=uid)
    return BiliHistoryResult(entries=entries, total=total, page=got_page, account=account, uid=uid)