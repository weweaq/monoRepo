"""Simple scheduled-job runner for gacore: cron-like triggers that run the agent headless.

Each job is a single-turn agent run: the scheduler builds a fresh graph, feeds the job's
prompt as the sole user message, runs to completion (no ask_user interaction — scheduled
jobs must be self-contained), and writes the agent's final reply to a per-run output file
plus the daily note. State (last_run timestamps) persists in a JSON file so the loop
survives restarts without re-firing missed jobs.

Design choices for simplicity (per the user's "简单做就可以"):
  - Single-process polling loop (time.sleep), no Redis / no APScheduler / no threads.
  - Schedule spec is either "HH:MM" (daily at that time) or "every Nd" / "every Nh" / "every Nm"
    (interval). Not a full cron parser — covers the "daily report" use case.
  - Each job runs in its own thread_id so MemorySaver state never collides with the REPL.
  - Output goes to logs/scheduled/{job}_{timestamp}.md and edit_daily("today", ...).
  - deliver_to routes the finished reply to a channel: "file" (default; write output +
    daily note) or "email" (also send via send_email). Unknown channels fall back to file.
  - Missed jobs are NOT backfilled: on restart, a job whose scheduled time already passed
    today simply waits for the next occurrence (last_run is updated to "today" to prevent
    a catch-up storm). This mirrors the "thundering herd" mitigation from the user's notes.
"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from gacore.audit import audit_report, cap_questions, cap_weekly, write_audit
from gacore.config import Config, load_dotenv
from gacore.feedback import save_delivered, stamp_report_bullets
from gacore.heartbeat import Heartbeat, run_dir
from gacore.jsonl_logger import get_logger
from gacore.observability import init_tracing, shutdown_tracing
from gacore.runtime import as_of_context, as_of_day, week_sunday
from gacore.langTrack.extract import RunResult, run_extract
from gacore.proactive import PROACTIVE_POOL, proactive_due, run_proactive_job

logger = get_logger("scheduler")

_SCHEDULE_FILE: Final = "schedule.json"
_STATE_FILE: Final = "schedule_state.json"
_OUTPUT_SUBDIR: Final = "scheduled"
_TIME_RE: Final = re.compile(r"^(\d{1,2}):(\d{2})$")
# P4：weekday 前缀形态（"Sun 20:30" / "周日 20:30"）——周报周日 20:30 专用
_WEEKDAY_TIME_RE: Final = re.compile(
    r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun|周一|周二|周三|周四|周五|周六|周日|周天)\s+(\d{1,2}):(\d{2})$",
    re.IGNORECASE,
)
_WEEKDAY_NUM: Final = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
    "周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6,
}
_INTERVAL_RE: Final = re.compile(r"^every\s+(\d+)\s*([dhm])$", re.IGNORECASE)
_POLL_INTERVAL_SECONDS: Final = 30

# KG 抽取 job（type="extract"）投递到独立单 worker 池：抽取内部自带 LLM 调用（六通道），
# 耗时不确定，绝不能阻塞轮询循环；与 PROACTIVE_POOL 隔离，避免两类重任务互相排队。
EXTRACT_POOL: Final = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kg-extract")

# Companion 两本日记 job（type="journal"）：内部有一次模型调用，同样不能占轮询循环。
JOURNAL_POOL: Final = ThreadPoolExecutor(max_workers=1, thread_name_prefix="companion-journal")
# 外部本地数据增量同步（type="sync"）：调用华为 connector 的 sync 脚本，独立单 worker。
SYNC_POOL: Final = ThreadPoolExecutor(max_workers=1, thread_name_prefix="life-sync")
# Life tick: the Companion's own heartbeat (design §16). Its own single worker keeps it
# from queueing behind proactive generation; a tick is cheap by design (0 LLM when empty).
LIFE_POOL: Final = ThreadPoolExecutor(max_workers=1, thread_name_prefix="companion-life")

# ---- 调度回复清洗与完成性校验（修复 2026-09-03 日报正文被 <summary>/DSML 标签污染）----
# <summary>...</summary> 完整块（GA 协议思考块）：qq.py 流式路径已在发送前剥离，调度/邮件路径补齐。
_SUMMARY_BLOCK_RE: Final = re.compile(r"<summary>.*?</summary>", re.DOTALL)
# 工具调用 DSL 的闭合标签残尾行：形如 </｜｜DSML｜｜parameter> / </||DSML||invoke> / </｜｜tool_calls>
# （｜=U+FF5C 全角竖线；兼容 0~1 个 ASCII "DSML" 中间标记，以及全角/半角竖线变体）。
# 仅匹配"整行只有闭合 + 标签关键字"的形式，避免误删正文普通文本。
# 正常开标签会以结构化 tool_calls 走 tools 节点、不落入 content，故此处只处理残尾闭合标签。
_TOOL_DSL_LINE_RE: Final = re.compile(
    r"(?m)^[ \t]*</[｜|\s]*D?S?M?L?[｜|\s]*(?:parameter|invoke|tool_calls)[｜|\s]*>[ \t]*$"
)


def _sanitize_reply(reply: str) -> str:
    """清洗调度产出正文：剥 <summary> 完整块、未闭合 <summary> 残渣、工具调用 DSL 残尾行。

    幂等：已清洗文本二次调用结果不变；任一类缺失（无 summary / 无 DSL 残标）均安全跳过。
    """
    if not reply:
        return reply
    text = reply
    # 1) 完整 <summary>...</summary> 思考块（跨行）
    text = _SUMMARY_BLOCK_RE.sub("", text)
    # 2) 若仍残留未闭合 <summary>（无对应闭合标签，其后即为思考残渣，正文本体未产出）-> 清到结尾
    if "<summary>" in text and "</summary>" not in text:
        text = text.split("<summary>", 1)[0]
    # 3) 工具调用 DSL 闭合标签残尾行（</...parameter|invoke|tool_calls>）
    text = _TOOL_DSL_LINE_RE.sub("", text)
    return text.strip()


def _is_incomplete_reply(raw: str, cleaned: str) -> bool:
    """是否"形似正文、实为残渣"：原始内容非空，但清洗后为空，说明只是 summary/DSML 残渣。"""
    return bool((raw or "").strip() and not (cleaned or "").strip())


# ---- 日报失败自动重试一次（2026-09-05，9/4 事故修复）----
# 触发：模型末条消息仅为 <summary>/DSML 残渣（INCOMPLETE）或空（EMPTY）——这类"没产出正文"
# 往往是模型单轮偷懒/误判完成，信息包素材是好的，重跑一次大概率能成篇。第二次仍失败才判败。
_RETRYABLE_REASONS: Final = frozenset({"INCOMPLETE_REPLY", "EMPTY_REPLY"})
_MAX_JOB_ATTEMPTS: Final = 2
# 重试 prompt：在已装配好信息包的 prompt 末尾追加强硬输出约束，Info Pack 只预取一次不重复组装。
_RETRY_PROMPT_SUFFIX: Final = (
    "\n\n[二次生成·硬约束] 上一轮你只输出了内部思考块(<summary>)或空内容，没有产出正式的日报正文。"
    "本次必须正常作答：\n"
    "1. 严禁输出 <summary> 或任何 XML/类标签样式的思考过程，也不要再调用任何工具，直接干干净净写正文。\n"
    "2. 正文是结构化 Markdown，按既定分节输出：# 今日状态 / # 工作日志 / # 个人观察 / "
    "# 关键变化 / # 明日计划（没内容的节连同标题一起整节省略）。\n"
    "3. 不要开场白、不要解释你在做什么，直接输出可阅读的邮件正文。"
)


def _make_retry_prompt(prompt: str) -> str:
    """Info Pack 已内嵌在 prompt 里，重试只需追加硬约束后缀，避免重复组装信息包。"""
    return prompt + _RETRY_PROMPT_SUFFIX


# 日报 job 的命名标记：凡 job.name 含该子串即视为"日报类"，触发信息包注入与跨日 onboard 导出。
_DAILY_JOB_MARKER: Final = "daily"
# 周报 id（`YYYY-Www`）：投递时不得走日报的「重生成 vN」版本计数。
_WEEK_ID_RE: Final = re.compile(r"^\d{4}-W\d{2}$")


def _is_daily_job(job: Job) -> bool:
    """日报类 job 判定（命名嗅探，命中 _DAILY_JOB_MARKER）。"""
    return _DAILY_JOB_MARKER in job.name.lower()


def _is_weekly_job(job: Job) -> bool:
    """周报类 job 判定（命名嗅探 weekly；P4 周报注入与投递路径的开关）。"""
    return "weekly" in job.name.lower()


@dataclass(slots=True)
class Job:
    """One scheduled job definition loaded from schedule.json.

    schedule is either "HH:MM" (daily) or "every N<d|h|m>" (interval).
    prompt is the self-contained instruction fed to the agent as the sole user message.
    deliver_to routes the finished reply to a channel: "file" (default) writes the output
    file + daily note, "email" additionally sends it via send_email; unknown values fall
    back to "file". email_to is the optional explicit recipient for the email channel —
    when empty the SMTP_TO / SMTP_USER env vars are used in that order.

    type == "proactive" marks a proactive-outreach job: run_loop dispatches it to the
    single-worker PROACTIVE_POOL instead of the blocking run_job path. window
    ("HH:MM-HH:MM", optional) restricts firing to that time-of-day window; an empty
    window means no restriction. cooldown_minutes (optional, 0 = off) enforces a
    minimum gap between consecutive triggers.

    type == "extract" marks a KG-extraction job: run_loop dispatches it to EXTRACT_POOL
    (its own single worker) where run_extract_job runs the deterministic extract CLI —
    no LLM graph, no prompt required, no delivery/daily-note writes.
    """

    name: str
    schedule: str
    prompt: str
    enabled: bool = True
    deliver_to: str = "file"
    email_to: str = ""
    max_turns: int = 20
    type: str = "job"
    window: str = ""
    cooldown_minutes: int = 0
    scene: str = ""  # proactive scene key (morning/night/idle/...); empty = derive from name
    target: str = ""  # proactive destination: ""/"c2c" (known users) or "group"


@dataclass(slots=True)
class JobState:
    """Persisted runtime state for one job: last_run ISO timestamp and run count."""

    last_run: str = ""
    run_count: int = 0


@dataclass
class ScheduleResult:
    """Outcome of one job execution: exit_reason, output path, duration, error if any."""

    job_name: str
    exit_reason: str | None
    output_path: str | None
    duration_seconds: float
    error: str | None = None
    reply: str = ""


def _to_int(value: object, default: int = 0) -> int:
    """Parse an int config value, falling back to default on invalid input."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _shadow_outreach_enabled() -> bool:
    """Shadow mode is on by default; ``COMPANION_SHADOW_OUTREACH=0`` mutes it."""
    import os

    return os.environ.get("COMPANION_SHADOW_OUTREACH", "1").strip() not in {
        "0",
        "false",
        "False",
        "off",
    }


def _log_outreach_shadow(cfg: Config, job: Job) -> None:
    """Log what the V2 decision layer would do for this proactive tick (never sends).

    Purely observational: the function writes one log line and returns. Any failure is
    swallowed so the existing proactive job always runs exactly as before.
    """
    if not _shadow_outreach_enabled():
        return
    try:
        from gacore.companion.config import load_companion_config
        from gacore.companion.identity import DEFAULT_ACTOR_ID, ActiveCardRepository
        from gacore.companion.outreach import log_shadow_decision
        from gacore.companion.store import CompanionStore

        companion = load_companion_config()
        if not companion.active:
            return
        actor_id = ActiveCardRepository().get(companion.owner_openid) or DEFAULT_ACTOR_ID
        log_shadow_decision(
            CompanionStore.from_config(cfg),
            actor_id,
            "owner",
            job_name=job.name,
        )
    except Exception:  # noqa: BLE001 — shadow mode must never disturb the real job
        import traceback

        logger.warning(
            "outreach shadow setup failed", job=job.name, stack_trace=traceback.format_exc()
        )


def _log_life_failure(fut: object) -> None:
    """Surface a top-level exception from a life-tick worker (never swallow)."""
    exc = fut.exception() if hasattr(fut, "exception") else None  # type: ignore[attr-defined]
    if exc is not None:
        logger.warning(
            "life tick worker crashed", error_type=type(exc).__name__, error_message=str(exc)
        )

def _log_proactive_failure(fut: object) -> None:
    """Log a top-level exception from a proactive worker (L1: never swallow)."""
    exc = fut.exception() if hasattr(fut, "exception") else None  # type: ignore[attr-defined]
    if exc is not None:
        logger.exception("proactive job raised top-level exception", exc=exc)


def _log_extract_failure(fut: object) -> None:
    """Log a top-level exception from an extract worker (L1: never swallow)."""
    exc = fut.exception() if hasattr(fut, "exception") else None  # type: ignore[attr-defined]
    if exc is not None:
        logger.exception("kg-extract job raised top-level exception", exc=exc)


def _log_sync_failure(fut: object) -> None:
    """Log a top-level exception from a life-sync worker (never dies silently)."""
    exc = fut.exception() if hasattr(fut, "exception") else None
    if exc is not None:
        logger.exception("life-sync job raised top-level exception", exc=exc)


def _log_journal_failure(fut: object) -> None:
    """Log a top-level exception from a companion-journal worker (L1: never swallow)."""
    exc = fut.exception() if hasattr(fut, "exception") else None  # type: ignore[attr-defined]
    if exc is not None:
        logger.exception("companion-journal job raised top-level exception", exc=exc)


def run_journal_job(job: Job, cfg: Config) -> object | None:
    """Write yesterday's two companion journals for the owner (V2-Step 1 trigger).

    Dispatched by run_loop for ``type == "journal"`` jobs into JOURNAL_POOL. The actor
    is the owner's current active card (or ``assistant-default``), so a card switch at
    midnight separates the two actors' diaries instead of mixing them.

    Never raises: a journal failure must not touch V1 chat or reflection. Returns the
    ``JournalOutcome`` (or ``None`` when skipped) so callers/tests can assert the code.
    """
    from gacore.companion.config import load_companion_config
    from gacore.companion.identity import DEFAULT_ACTOR_ID, ActiveCardRepository
    from gacore.companion.journal import generate_due_journals
    from gacore.companion.store import CompanionStore

    start = time.monotonic()
    try:
        companion = load_companion_config()
        if not companion.active or not companion.owner_openid:
            logger.info(
                "companion journal skipped: feature inactive or owner missing",
                job=job.name,
            )
            return None
        actor_id = ActiveCardRepository().get(companion.owner_openid) or DEFAULT_ACTOR_ID
        store = CompanionStore.from_config(cfg)
        outcome = generate_due_journals(store, actor_id, "owner")
        # Same daily slot sweeps promises: active→overdue→failed, no model involved.
        from gacore.companion.commitment import sweep_overdue

        swept = sweep_overdue(store)
        logger.info(
            "companion journal finished",
            job=job.name,
            actor_id=actor_id,
            code=getattr(outcome, "code", None),
            ok=getattr(outcome, "ok", None),
            journals=len(getattr(outcome, "journals", ()) or ()),
            commitments_overdue=swept.get("overdue", 0),
            commitments_failed=swept.get("failed", 0),
            duration_seconds=round(time.monotonic() - start, 2),
        )
        return outcome
    except Exception as e:  # noqa: BLE001 — worker must not leak the exception to the pool
        logger.exception("companion journal failed", exc=e, job=job.name)
        return None


def _parse_tool_payload(raw: object) -> dict[str, object]:
    """qq_push returns a dict; as a tool its ``.invoke`` may hand back a repr string."""
    if isinstance(raw, dict):
        return raw
    text = str(raw)
    try:
        import json

        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"error": "bad_result"}
    except ValueError:
        pass
    try:
        import ast

        parsed = ast.literal_eval(text)
        return parsed if isinstance(parsed, dict) else {"error": "bad_result"}
    except (ValueError, SyntaxError):
        return {"error": "bad_result", "raw": text[:200]}


def _deliver_or_raise(tool: object, text: str, owner_openid: str | None) -> None:
    """Send via qq_push and raise unless the platform really returned message ids.

    A push that reports ``error``/no ids is a **failure**: nothing may be recorded as
    ``proactive.message.sent`` on the strength of "the call did not throw".
    """
    raw = tool.invoke({"message": text, "to": owner_openid})  # type: ignore[attr-defined]
    payload = _parse_tool_payload(raw)
    if payload.get("error"):
        raise RuntimeError(f"qq_push failed: {payload.get('error')}")
    if payload.get("status") != "sent" or not payload.get("ids"):
        raise RuntimeError(f"qq_push did not confirm delivery: {str(payload)[:200]}")


def run_life_tick_job(job: Job, cfg: Config) -> object | None:
    """One Companion life tick (design §16): sense → decide → act → record.

    Never raises into the pool; the tick runner itself catches everything. Delivery reuses
    the same ``qq_push`` tool as the existing proactive job, so message rhythm and receipts
    stay identical to V1.
    """
    start = time.monotonic()
    try:
        from gacore.companion.config import load_companion_config
        from gacore.companion.identity import DEFAULT_ACTOR_ID, ActiveCardRepository
        from gacore.companion.loop import run_life_tick
        from gacore.companion.store import CompanionStore
        from gacore.tools import build_tool_list

        companion = load_companion_config()
        if not companion.active or not companion.owner_openid:
            logger.info("companion life tick skipped: feature inactive or owner missing", job=job.name)
            return None
        actor_id = ActiveCardRepository().get(companion.owner_openid) or DEFAULT_ACTOR_ID
        store = CompanionStore.from_config(cfg)
        tools = {tool.name: tool for tool in build_tool_list(cfg)}

        def sender(text: str) -> None:
            _deliver_or_raise(tools["qq_push"], text, companion.owner_openid)

        def invoker(tool_name: str, args: dict[str, object] | None = None) -> str:
            tool = tools.get(tool_name)
            if tool is None:
                raise RuntimeError(f"unknown tool: {tool_name}")
            return str(tool.invoke(dict(args or {})))[:2000]

        result = run_life_tick(
            store,
            actor_id,
            "owner",
            sender=sender,
            invoker=invoker,
        )
        logger.info(
            "companion life tick finished",
            job=job.name,
            actor_id=actor_id,
            action=getattr(result, "action", None),
            reason=getattr(result, "reason", None),
            sent=bool(getattr(result, "sent_text", None)),
            goal_id=getattr(result, "goal_id", None),
            llm_calls=getattr(result, "llm_calls", 0),
            error=getattr(result, "error", None),
            duration_seconds=round(time.monotonic() - start, 2),
        )
        return result
    except Exception as exc:  # noqa: BLE001 — worker must not leak to the pool
        logger.exception("companion life tick failed", exc=exc, job=job.name)
        return None


def run_extract_job(job: Job, cfg: Config, for_day: str | None = None) -> RunResult | None:
    """Run one KG extraction (deterministic subsystem; no LLM graph, no delivery).

    Dispatched by run_loop for ``type == "extract"`` jobs into EXTRACT_POOL. Unlike
    run_job this never builds a prompt, never runs the agent graph, never delivers, and
    never writes a daily note — the extract CLI already persists everything into the
    ``kg_*`` tables, which the daily info pack reads read-only.

    Target-day semantics mirror ``_build_job_prompt``'s today convention: default is
    ``for_day`` when set (historical re-run), else today. The 23:30 slot therefore
    covers the day up to that minute only — the last ~20 minutes before the 23:50
    daily-report do not enter the same day's graph (accepted trade-off, S5).

    Failures are logged here and swallowed so a worker exception never dies silently in
    the pool thread. run_extract returns a RunResult for channel-level failures but can
    still raise on setup errors (material load / missing prompt / DB write); the
    surrounding try/except captures those.
    """
    day = for_day or datetime.now(UTC).astimezone().date().isoformat()
    start = time.monotonic()
    try:
        result = run_extract(day, cfg)
        logger.info(
            "kg-extract finished",
            job=job.name,
            day=day,
            status=result.status,
            rows=result.rows,
            material_chars=result.material_chars,
            duration_seconds=round(time.monotonic() - start, 2),
        )
        return result
    except Exception as e:  # noqa: BLE001 — worker must not leak the exception to the pool
        logger.exception("kg-extract failed", exc=e, job=job.name, day=day)
        return None


def run_sync_job(job: Job, cfg: Config) -> dict[str, object] | None:
    """Run external local-data incremental sync (currently Huawei health connector)."""
    python = cfg.huawei_python
    connector_root = cfg.huawei_connector_root
    db_path = cfg.huawei_db_path
    if not python or not python.is_file() or not connector_root or not connector_root.is_dir() or not db_path:
        logger.warning(
            "life-sync skipped: Huawei connector runtime not configured",
            python=str(python) if python else "",
            connector_root=str(connector_root) if connector_root else "",
        )
        return None
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    start = time.monotonic()
    try:
        proc = subprocess.run(
            [
                str(python),
                "-m",
                "scripts.sync_health",
                "--db",
                str(db_path),
            ],
            cwd=str(connector_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.error(
            "life-sync failed",
            job=job.name,
            error_type=type(exc).__name__,
            stack_trace=str(exc),
        )
        return None
    ok = proc.returncode == 0
    log_kwargs = {
        "job": job.name,
        "exit_code": proc.returncode,
        "duration_seconds": round(time.monotonic() - start, 2),
        "output": (proc.stdout or proc.stderr or "")[-1000:],
    }
    if ok:
        logger.info("life-sync finished", **log_kwargs)
    else:
        logger.error("life-sync failed", **log_kwargs)
    return {"exit_code": proc.returncode, "stdout": (proc.stdout or "")[-2000:]}


def load_jobs(cfg: Config) -> list[Job]:
    """Load enabled jobs from config/schedule.json; return empty list when missing or invalid."""
    path = cfg.asset_dir.parent / _SCHEDULE_FILE
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.error("Failed to load schedule.json", error_type=type(e).__name__, stack_trace=str(e))
        return []
    jobs_raw = raw.get("jobs", []) if isinstance(raw, dict) else []
    jobs: list[Job] = []
    for item in jobs_raw:
        if not isinstance(item, dict):
            continue
        try:
            kind = item.get("type", "job")
            if kind in ("proactive", "extract", "sync"):
                # M2: proactive jobs are scene-driven, so a missing prompt is allowed and
                # falls back to the scene-derived default inside build_proactive_prompt.
                # extract/sync jobs carry no LLM prompt at all, so a missing prompt must
                # not trip the KeyError skip below.
                prompt = item.get("prompt", "")
            else:
                # Non-proactive jobs keep the required-prompt contract: a malformed entry
                # (missing prompt) is still skipped below via KeyError.
                prompt = item["prompt"]
            jobs.append(
                Job(
                    name=item["name"],
                    schedule=item["schedule"],
                    prompt=prompt,
                    enabled=item.get("enabled", True),
                    deliver_to=item.get("deliver_to", "file"),
                    email_to=item.get("email_to", ""),
                    max_turns=item.get("max_turns", 20),
                    type=kind,
                    window=item.get("window", ""),
                    cooldown_minutes=_to_int(item.get("cooldown_minutes", 0)),
                    scene=item.get("scene", ""),
                    target=str(item.get("target", "") or ""),
                )
            )
        except (KeyError, TypeError) as e:
            logger.warning("Skipping malformed job", job=item, error=str(e))
    return [j for j in jobs if j.enabled]


def load_state(cfg: Config) -> dict[str, JobState]:
    """Load persisted job states from memory/schedule_state.json; empty dict when missing."""
    path = cfg.memory_dir / _STATE_FILE
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    states: dict[str, JobState] = {}
    for name, data in raw.items():
        if isinstance(data, dict):
            states[name] = JobState(
                last_run=data.get("last_run", ""),
                run_count=data.get("run_count", 0),
            )
    return states


def save_state(cfg: Config, states: dict[str, JobState]) -> None:
    """Persist job states to memory/schedule_state.json (atomic best-effort)."""
    cfg.memory_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.memory_dir / _STATE_FILE
    payload = {name: asdict(s) for name, s in states.items()}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def next_run_time(schedule: str, last_run: str | None, now: datetime) -> datetime | None:
    """Compute the next due time for a schedule spec.

    Supports:
      - "HH:MM" → daily at that time. If today's slot already passed (and last_run was today),
        returns tomorrow at HH:MM.
      - "every N<m|h|d>" → interval from last_run (or now if never run).

    Returns None for unparseable schedules.
    """
    # Interval form: "every 30m", "every 6h", "every 2d"
    m = _INTERVAL_RE.match(schedule)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        delta = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]
        if not last_run:
            # Never run before: an interval job (e.g. the 2h life tick) must start now,
            # otherwise the first dispatch can never happen (candidate would be now+delta).
            return now
        base = _parse_iso(last_run) or now
        # Return the slot that just became due, even if it is already in the past: that is
        # what makes an overdue interval job fire (catch-up once), exactly like the daily
        # branch. Walking forward to a future slot would make is_due(now >= next)永远为假.
        return base + delta

    # Weekday form: "Sun 20:30" / "周日 20:30" — 该weekday的 HH:MM（P4 周报）
    m = _WEEKDAY_TIME_RE.match(schedule)
    if m:
        wd = _WEEKDAY_NUM[m.group(1).lower()]
        hour, minute = int(m.group(2)), int(m.group(3))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        days_ahead = (wd - now.weekday()) % 7
        slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days_ahead)
        last = _parse_iso(last_run) if last_run else None
        if last and last >= slot:
            slot += timedelta(days=7)  # 本周槽位已跑过 → 下周
        # 注意：槽位已过但未跑过时必须原样返回（now >= slot 即到期，迟到补跑），
        # 与 daily "HH:MM" 分支同语义——修复前这里无条件 +7 天，导致到期窗口零宽、job 永不触发。
        return slot

    # Daily time form: "HH:MM"
    m = _TIME_RE.match(schedule)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        today_slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        last = _parse_iso(last_run) if last_run else None
        # If never ran or last run was before today's slot, and slot hasn't passed → run today.
        if last is None or last < today_slot:
            if now >= today_slot:
                return today_slot
            return today_slot
        # Already ran today's slot → next is tomorrow.
        return today_slot + timedelta(days=1)

    return None


def _parse_iso(ts: str) -> datetime | None:
    """Parse an ISO timestamp string; return None on failure."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


def is_due(job: Job, state: JobState, now: datetime) -> bool:
    """Return True when the job should fire right now (now >= next_run_time)."""
    nxt = next_run_time(job.schedule, state.last_run, now)
    if nxt is None:
        return False
    return now >= nxt


def _build_job_prompt(job: Job, cfg: Config, for_day: str | None = None, for_week: str | None = None) -> str:
    """Compose the user prompt for one job.

    For the daily-report job, prepend the precomputed "当日信息包" (daily info pack) as
    a leading section of the user message — the main channel chosen in
    daily-report-redesign-v2: zero change to GAState / context.py. The pack carries the
    deterministic daily facts (B站/Edge/git/文件活动/画像素材/ncm 基线/前日日报) so the
    LLM can focus on dynamic retrieval (search_daily) and writing. Any failure while
    building the pack falls back to the plain prompt so the job still runs.

    for_day: ISO date — when set (historical re-run), the info pack is built for that
    day instead of today. Defaults to today so scheduled runs are unchanged.
    """
    prompt = job.prompt
    if "daily" in job.name.lower():
        try:
            from gacore.daily_info_pack import (
                build_info_pack,
                cap_lines,
                last_pack_stats,
                write_pack_detail,
                write_pack_health,
            )
            from gacore.feedback import list_active_corrections, list_active_preferences

            today = for_day or datetime.now(UTC).astimezone().date().isoformat()

            # ---- C4③/C8 注入块：块顺序即优先级，人工输入恒在信息包之前。----
            # 订正/偏好块独立于 PACK_BUDGET（_cap_lines 自带上限），保证最高优先级
            # 素材不会被 9 源预算挤掉；correction_chars 进 health jsonl 供观测。
            corrections_block = ""
            prefs_block = ""
            correction_chars = 0
            try:
                corrections = list_active_corrections(cfg, today)
                if corrections:
                    lines = [f"〔人工订正·{today}〕以下为人工确认事实，优先级高于一切自动数据源："]
                    lines += [f"- {r.get('anchor', '')} {r.get('text', '')}" for r in corrections]
                    corrections_block = cap_lines("\n".join(lines), 600)
                    correction_chars = len(corrections_block)
                prefs = list_active_preferences(cfg)
                if prefs:
                    plines = ["〔用户偏好〕以下是用户对日报的偏好，写作时遵循："]
                    plines += [f"- {r.get('text', '')}" for r in prefs]
                    prefs_block = cap_lines("\n".join(plines), 400)
            except Exception as inj_exc:  # noqa: BLE001 — 注入失败降级为无订正块，job 照常
                logger.warning(
                    "corrections/preferences injection failed",
                    job=job.name,
                    date=today,
                    error_type=type(inj_exc).__name__,
                )

            info_pack = build_info_pack(today, cfg)
            blocks = [b for b in (corrections_block, prefs_block, info_pack) if b]
            if blocks:
                prompt = "\n\n".join(blocks) + f"\n\n{job.prompt}"
                logger.info(
                    "daily info pack injected into user prompt",
                    job=job.name,
                    date=today,
                    info_pack_chars=len(info_pack),
                    correction_chars=correction_chars,
                )
                # ---- C1 v0.7 体检落盘钩子（best-effort：落盘失败不影响 job）----
                # stats 由 build_info_pack 薄包装暂存（last_pack_stats）；测试替换该 seam
                # 时取不到统计 → 跳过落盘，scheduler 测试的 fake pack 不会写出文件。
                pack_stats = last_pack_stats()
                if pack_stats:
                    trigger = "rerun" if for_day else "scheduled"
                    try:
                        write_pack_health(
                            cfg, today, job.name, trigger, pack_stats, len(info_pack),
                            correction_chars=correction_chars,
                        )
                        for _st in pack_stats:
                            write_pack_detail(
                                cfg,
                                today,
                                _st.get("key", ""),
                                _st.get("title", ""),
                                _st.get("status", ""),
                                _st.get("detail_body", ""),
                                _st.get("pack_body", ""),
                                _st.get("packed_body", ""),
                            )
                    except Exception as dump_exc:  # noqa: BLE001 — 落盘失败不阻断 job
                        logger.warning(
                            "daily info pack health dump failed",
                            job=job.name,
                            date=today,
                            error_type=type(dump_exc).__name__,
                            stack_trace=str(dump_exc),
                        )
        except Exception as e:  # noqa: BLE001 — never let the pack break the job
            logger.warning(
                "daily info pack build failed; falling back to plain prompt",
                job=job.name,
                error_type=type(e).__name__,
                stack_trace=str(e),
            )
    if _is_weekly_job(job):
        # P4 周报：数字区（程序填）+ 候选清单 + 上期回看指引 前置注入；铁律=数字只读。
        # for_week：历史周重跑（rerun --week）时以该周为窗口，否则取本周。
        try:
            from gacore.qa_store import open_questions
            from gacore.runtime import week_sunday
            from gacore.tools.daily_notes import load_recent_daily_summaries
            from gacore.weekly_stats import collect_week_numbers, pending_candidates, prev_week, week_now

            week = for_week or week_now()
            sunday = week_sunday(week) or ""
            numbers = collect_week_numbers(cfg, week)
            # 一周素材（决策 33）：系统 prompt 只注入最近 2 天笔记，周报要写"三条变化"必须
            # 自己看满 7 天，否则只能编日期。as_of=周日 保证不越界。
            week_notes = load_recent_daily_summaries(cfg, days=7, as_of=sunday or None)
            opens = open_questions(cfg, before_date=sunday or None)
            open_lines = (
                "\n".join(f"- {q.get('question', '')}" for q in opens)
                if opens
                else "- （本周无未答提问，「本周未解」节整节省略）"
            )
            cands = pending_candidates(cfg)
            if cands:
                cand_lines = "\n".join(
                    f"- [候选-{i}] {c['question']} → {c['answer']}" for i, c in enumerate(cands, 1)
                )
            else:
                cand_lines = "- （本周无待确认候选，「画像候选」节整节省略）"
            prompt = (
                f"{numbers}\n\n〔本周笔记摘要（周一至周日，三条变化取证用）〕\n"
                f"{week_notes or '（本周无笔记）'}\n\n"
                f"〔本周未答提问（原样引用，勿重复问）〕\n{open_lines}\n\n"
                f"〔画像候选（原样转述，禁止改写）〕\n{cand_lines}\n\n"
                f"〔上期周报〕logs/delivered_weekly/{prev_week(week)}.md"
                "（用 file_read 读取做回看；不存在则本篇为首期）\n\n" + job.prompt
            )
            logger.info(
                "weekly numbers injected into user prompt",
                job=job.name,
                week=week,
                numbers_chars=len(numbers),
                notes_chars=len(week_notes),
                open_questions=len(opens),
                candidates=len(cands),
            )
        except Exception as e:  # noqa: BLE001 — 注入失败回退裸 prompt，job 照常
            logger.warning(
                "weekly numbers build failed; falling back to plain prompt",
                job=job.name,
                error_type=type(e).__name__,
                stack_trace=str(e),
            )
    # 3.0 拍板 3：日报「想问你」节与出题人共享同一份提问阶梯铁律（单一文本源）。
    if _is_daily_job(job):
        from gacore.question_composer import LADDER_RULES

        prompt += (
            "\n\n"
            + LADDER_RULES
            + "\n（以上阶梯适用于正文「想问你」节：默认 L1；仅当信息包/素材出现跨信号异常时才 L3，"
            "铺垫句可引用数据，问句指向原因或感受。）"
        )
    # 历史重跑铁律（配合 runtime.as_of 栅栏）：把"模拟视角"在用户消息层再钉一次，
    # 双保险防目标日之后的信息（笔记/问答/实时数据）渗入正文。
    if for_day:
        prompt += (
            f"\n\n〔重跑铁律〕本任务为 {for_day} 的历史重跑（模拟视角：今天={for_day}，此刻={for_day} 23:59）："
            f"信息包、记忆与一切“今日”口径均以 {for_day} 为准；{for_day} 之后发生的一切"
            "（每日笔记、问答、实时统计、候选答案）都是未来信息，严禁写入正文；明日计划按目标日的次日书写。"
        )
    elif for_week:
        _sunday = week_sunday(for_week)
        prompt += (
            f"\n\n〔重跑铁律〕本任务为 {for_week} 周报的历史重跑（模拟视角：今天=周日 {_sunday}，此刻=23:59）："
            f"数字区、候选与回看均以该周为窗口；{_sunday} 之后的一切均属未来，严禁写入。"
        )
    return prompt


def run_job(
    job: Job,
    cfg: Config,
    graph_runner: Callable[[str, Config, int], str | None] | None = None,
    for_day: str | None = None,
    for_week: str | None = None,
    deliver: bool = True,
) -> ScheduleResult:
    """Execute one job: run the agent headless, capture reply, write output + daily note.

    graph_runner is the injection seam for tests: production passes None (uses the real
    build_graph + run_once), tests pass a fake that returns a canned reply without LLM.

    for_day: ISO date — historical re-run: info pack + trajectory map are produced for
    that day instead of today; email/note/output still land under today's timestamp but
    carry the historical day's data. Defaults to None (today).

    deliver: when False, skip channel delivery (email etc.) — output archive and daily
    note are still written. Used by `python -m gacore.rerun --no-email`.

    Historical runs (for_day/for_week) execute inside an "as-of" fence (runtime.as_of_context):
    the clock anchor, get_time, memory-note injection and memory writes all treat the target
    day as "today", so post-target events can never leak into the regenerated report.

    The reply is extracted from the final state's last AIMessage content.
    """
    with as_of_context(for_day or week_sunday(for_week)):
        if graph_runner is not None:
            # 测试缝不入生产投递：fake runner 的 "[test reply ...]" 绝不允许走邮件/QQ 真通道。
            # 2026-10-27 五连推事故：TestRunJob 用 daily-report 名 + 默认 deliver=True，
            # _qq_targets 读仓库级真实 known_users（不吃 tmp root）→ 五条测试桩推到真实 QQ。
            deliver = False
        return _run_job(job, cfg, graph_runner, for_day, for_week, deliver)


def _run_job(
    job: Job,
    cfg: Config,
    graph_runner: Callable[[str, Config, int], str | None] | None = None,
    for_day: str | None = None,
    for_week: str | None = None,
    deliver: bool = True,
) -> ScheduleResult:
    start = time.monotonic()
    name = job.name
    logger.info("Job started", job=name, schedule=job.schedule)
    error: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    reply = ""
    raw_reply = ""
    exit_reason: str | None = None
    prompt = job.prompt
    try:
        prompt = _build_job_prompt(job, cfg, for_day, for_week=for_week)
        # 失败自动重试一次：首次仅得残渣/空正文（INCOMPLETE/EMPTY）→ 换硬约束 prompt 重跑。
        # 信息包在第一次 prompt 里已装配，重试只追加约束后缀，不重复组装信息包。
        active_prompt = prompt
        for attempt in range(_MAX_JOB_ATTEMPTS):
            if graph_runner is None:
                exit_reason, reply, raw_reply = _default_graph_runner(
                    active_prompt, cfg, job.max_turns, for_day
                )
            else:
                exit_reason = graph_runner(active_prompt, cfg, job.max_turns)
                reply = f"[test reply for {name}]"
                raw_reply = reply
            if (
                attempt == 0
                and exit_reason in _RETRYABLE_REASONS
                and _is_daily_job(job)
            ):
                logger.warning(
                    "Job reply incomplete/empty; retrying once",
                    job=name,
                    exit_reason=exit_reason,
                )
                active_prompt = _make_retry_prompt(prompt)
                continue
            break
    except Exception as e:  # noqa: BLE001 — scheduler must not crash on one job failure
        error = f"{type(e).__name__}: {e}"
        error_type = type(e).__name__
        error_message = str(e)
        logger.exception("Job failed", exc=e, job=name, error=error)
        exit_reason = "AGENT_ERROR"

    # 完成性校验：模型末条消息仅为 summary/工具DSML 残渣（INCOMPLETE_REPLY）或为空
    # （EMPTY_REPLY，如 09-04 00:21 重跑）时按失败处理——不投递"成功"邮件、不写 OK
    # 附注、不触发跨日 onboard 导出，避免污染下游（09-03/09-04 事故修复点）。
    if error is None and exit_reason == "INCOMPLETE_REPLY":
        error = (
            "INCOMPLETE_REPLY: 模型末条消息仅为 <summary>/工具调用DSML 残渣，"
            "未产出可交付的日报正文"
        )
        error_type = exit_reason
        error_message = error
        logger.warning("Job reply incomplete; marked as failed", job=name, exit_reason=exit_reason)
    elif error is None and exit_reason == "EMPTY_REPLY":
        error = "EMPTY_REPLY: 模型未产出任何 AIMessage 正文（空回复）"
        error_type = exit_reason
        error_message = error
        logger.warning("Job reply empty; marked as failed", job=name, exit_reason=exit_reason)
    duration = time.monotonic() - start
    output_path = _write_output(cfg, job, reply, error, prompt=prompt, raw_reply=raw_reply)
    _write_daily_note(cfg, job, reply, error)
    # Episodic memory: after a successful daily-report run, embed the day's daily
    # note into the separate day-tagged vector table so future conversation can recall
    # "那天发生了什么" via vector search (阶段三). Best-effort only — a vector failure
    # must never fail the report delivery.
    if error is None and _is_daily_job(job):
        try:
            _sync_episodic(cfg, for_day)
        except Exception as e:  # noqa: BLE001 — vector sync must never break the report
            logger.error("episodic sync failed", job=name, error_type=type(e).__name__, stack_trace=str(e))
    if deliver:
        deliver_reply = reply
        if error is None and _is_daily_job(job) and (reply or "").strip():
            # 投递正文统一打 [节-序号] 锚点并落真相源：用户按锚点回指订正，
            # 反馈读写与邮件/QQ 看到的是同一份正文。钉锚失败绝不影响投递。
            try:
                # 想问你硬闸（spec §5.3）：>5 截断、无依据条删除，只动该节
                gated, questions_gated = cap_questions(reply)
                if questions_gated:
                    logger.warning("report questions gated", job=name)
                deliver_reply = stamp_report_bullets(gated)
                save_delivered(
                    cfg, for_day or datetime.now(UTC).astimezone().date().isoformat(), deliver_reply
                )
            except Exception as e:  # noqa: BLE001 — stamping must never break delivery
                logger.error(
                    "anchor stamping failed; delivering raw",
                    job=name,
                    error_type=type(e).__name__,
                    stack_trace=str(e),
                )
                deliver_reply = reply
            # 投递后审计钩子（决策 2：只标记不阻断，位置在 save_delivered 与 _deliver 之间）
            audit_day = for_day or datetime.now(UTC).astimezone().date().isoformat()
            try:
                _audit_delivered(cfg, audit_day)
            except Exception as e:  # noqa: BLE001 — audit must never break delivery
                logger.error(
                    "report audit hook failed",
                    job=name,
                    error_type=type(e).__name__,
                    stack_trace=str(e),
                )
            # 想问你种入 qa 库（P3）：回答回路的数据源，同样 best-effort
            try:
                _seed_qa(cfg, audit_day, deliver_reply)
            except Exception as e:  # noqa: BLE001 — qa seeding must never break delivery
                logger.error(
                    "qa seed hook failed",
                    job=name,
                    error_type=type(e).__name__,
                    stack_trace=str(e),
                )
        if error is None and _is_weekly_job(job) and (reply or "").strip():
            # P4 周报投递：cap(limit=3) → stamp → delivered_weekly/{week}.md → 审计 + pending + QQ 提醒
            from gacore.weekly_eval import push_weekly_notice, set_pending_weekly
            from gacore.weekly_stats import week_now, write_weekly

            week = for_week or week_now()
            try:
                gated, questions_gated = cap_questions(reply, limit=3)
                if questions_gated:
                    logger.warning("weekly questions gated", job=name)
                gated_in = gated
                gated, dropped = cap_weekly(gated)
                if dropped or len(gated) < len(gated_in):
                    logger.warning(
                        "weekly length gated",
                        job=name,
                        dropped=dropped,
                        chars=len(gated),
                    )
                deliver_reply = stamp_report_bullets(gated)
                write_weekly(cfg, week, deliver_reply)
            except Exception as e:  # noqa: BLE001 — stamping must never break delivery
                logger.error(
                    "weekly stamping failed; delivering raw",
                    job=name,
                    error_type=type(e).__name__,
                    stack_trace=str(e),
                )
                deliver_reply = reply
            for label, hook in (
                ("weekly audit hook", lambda: _audit_delivered(cfg, week)),
                ("weekly qa seed", lambda: _seed_qa(cfg, week, deliver_reply)),
                ("weekly pending state", lambda: set_pending_weekly(cfg, week)),
                ("weekly qq notice", lambda: push_weekly_notice(cfg, week)),
            ):
                try:
                    hook()
                except Exception as e:  # noqa: BLE001 — 周报 best-effort 钩子各自兜底
                    logger.error(
                        f"{label} failed",
                        job=name,
                        week=week,
                        error_type=type(e).__name__,
                        stack_trace=str(e),
                    )
            for_day = week  # 邮件主题与下游统一用 week id
        _deliver(job, cfg, deliver_reply, error, for_day=for_day)
        # 日报正文同步推 QQ（邮件=存档，QQ=交互面）：正文分段 + 想问你随行 + 回复指引，
        # 推送成功即对当日问题计一次触达（裸回答当晚生效）。best-effort，绝不影响邮件。
        if error is None and _is_daily_job(job) and (deliver_reply or "").strip():
            qq_day = for_day or datetime.now(UTC).astimezone().date().isoformat()
            try:
                _push_daily_to_qq(cfg, qq_day, deliver_reply)
            except Exception as e:  # noqa: BLE001 — QQ 推送失败绝不影响投递
                logger.error(
                    "daily qq push hook failed",
                    job=name,
                    day=qq_day,
                    error_type=type(e).__name__,
                    stack_trace=str(e),
                )
    else:
        logger.info("delivery skipped (deliver=False)", job=name)

    # Cross-day rollover: after a successful daily-report run, export an onboard
    # memory pack (recent daily summaries + long-term persona) for the QQ frontend
    # to consume on the first message of the new day. Best-effort only — a failure
    # here must never block the report itself.
    if error is None and _is_daily_job(job):
        if as_of_day():
            # 历史重跑不刷新跨日 rollover 包：原日运行已导出过，且 as_of 窗口的摘要把
            # 明天真实首条消息的记忆喂错成历史窗口。
            logger.info("onboard pack export skipped (historical rerun)", job=name, as_of=as_of_day())
        else:
            try:
                _export_onboard_pack(cfg)
            except Exception as e:  # noqa: BLE001 — pack export must never break the job
                logger.error("onboard pack export failed", job=name, error_type=type(e).__name__, stack_trace=str(e))

    logger.info(
        "Job finished",
        job=name,
        exit_reason=exit_reason,
        status="ok" if error is None else "error",
        error_type=error_type,
        error_message=error_message,
        duration_seconds=round(duration, 2),
        output_path=output_path,
    )
    return ScheduleResult(
        job_name=name,
        exit_reason=exit_reason,
        output_path=output_path,
        duration_seconds=duration,
        error=error,
        reply=reply,
    )


def _default_graph_runner(
    prompt: str, cfg: Config, max_turns: int, for_day: str | None = None
) -> tuple[str | None, str, str]:
    """Build a fresh graph and run the prompt as a single-turn headless agent run.

    Returns (exit_reason, reply_text, raw_reply_text) — the reply is extracted from the
    last AIMessage in the final state; raw_reply is the pre-sanitize original (for the
    run archive). Scheduled jobs are single-turn, so the last AI message is the agent's
    final answer.
    """
    from langchain_core.messages import AIMessage

    from gacore.graph import build_graph, run_once

    graph = build_graph(cfg=cfg)
    thread_id = f"sched-{uuid.uuid4().hex[:8]}"
    state = run_once(
        graph, prompt, thread_id=thread_id, max_turns=max_turns, target_day=for_day
    )
    exit_reason = state.get("exit_reason")
    reply = ""
    messages = state.get("messages") or []
    for msg in reversed(messages):
        if isinstance(msg, AIMessage) and isinstance(msg.content, str) and msg.content:
            reply = msg.content
            break
    raw_reply = reply
    reply = _sanitize_reply(reply)
    if _is_incomplete_reply(raw_reply, reply):
        # 末条消息实际是 <summary>/工具DSML 残渣而非正文（如 09-03 事故）→ 标记未完成，
        # 交由 run_job 视为失败处理，禁止把垃圾当成功交付。
        return "INCOMPLETE_REPLY", reply, raw_reply
    if not reply.strip():
        # 末条消息为空（如 09-04 00:21 重跑的 empty reply）→ 同样按失败处理，
        # 不投递"成功"邮件。
        return "EMPTY_REPLY", reply, raw_reply
    return exit_reason, reply, raw_reply


_REPLY_CACHE: Final = "_last_scheduled_reply"  # legacy; kept for backward-compat of state files


def _reconstruct_system_prompt(prompt: str, cfg: Config) -> str:
    """Best-effort reproduce the system prompt the run actually used.

    GA rebuilds the system prompt per model call (GAPromptMiddleware); for scheduled
    runs the state is a fresh new_state(prompt) with no rollover/output_mode overrides,
    so rebuilding here is faithful up to the second-level time anchor. Returns "" on
    any failure — archiving must never break the job.
    """
    try:
        from gacore.context import build_system_prompt
        from gacore.state import new_state

        return build_system_prompt(new_state(prompt, cfg), cfg)
    except Exception as e:  # noqa: BLE001 — archive helper degrades to empty
        logger.warning("system prompt reconstruction failed", error_type=type(e).__name__, stack_trace=str(e))
        return ""


def _write_output(
    cfg: Config,
    job: Job,
    reply: str,
    error: str | None,
    *,
    prompt: str | None = None,
    raw_reply: str = "",
) -> str | None:
    """Write the run's full input/output archive to logs/scheduled/{job}_{timestamp}.md.

    Sections: metadata → System Prompt (reconstructed) → User Prompt (assembled, i.e.
    info pack + job prompt — NOT the bare job prompt) → Reply (sanitized, what got
    delivered) → Reply (raw, pre-sanitize). This is the "到底用什么生成了日报"
    troubleshooting artifact (2026-09-04); the per-model-call request log lives in
    logs/llm_calls/<date>.jsonl (middleware).
    """
    out_dir = cfg.logs_dir / _OUTPUT_SUBDIR
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).astimezone().strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"{job.name}_{ts}.md"
    assembled_prompt = prompt if prompt is not None else job.prompt
    system_prompt = _reconstruct_system_prompt(assembled_prompt, cfg) if _is_daily_job(job) else ""
    today = datetime.now(UTC).astimezone().date().isoformat()
    lines = [
        f"# Scheduled Job: {job.name}",
        f"- time: {datetime.now(UTC).astimezone().isoformat(timespec='seconds')}",
        f"- schedule: {job.schedule}",
        f"- error: {error or 'none'}",
        f"- llm_call_log: logs/llm_calls/{today}.jsonl",
        "",
    ]
    if system_prompt:
        lines += ["## System Prompt (reconstructed)", "", system_prompt, ""]
    lines += [
        "## User Prompt (assembled, incl. info pack)",
        "",
        assembled_prompt,
        "",
        "## Reply",
        "",
        reply or "(empty reply)",
        "",
        "## Reply (raw model output, pre-sanitize)",
        "",
        raw_reply or "(empty)",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8", newline="")
    return str(path)


def _write_daily_note(cfg: Config, job: Job, reply: str, error: str | None) -> None:
    """Append a bullet to today's daily note recording this scheduled run."""
    if _is_weekly_job(job):
        # 周报不落 daily note（决策 32）：正文片段进每日笔记会污染 last_seen 证据与次日日报上下文
        return
    # Imported here to avoid a circular import at module load (daily_notes imports config).
    from gacore.tools.daily_notes import edit_daily

    today = datetime.now(UTC).astimezone().date().isoformat()
    status = f"FAILED ({error})" if error else "OK"
    # 写入前同样清洗，杜绝 <summary>/DSML 残渣进 daily note（与调度回复清洗同源）
    snippet = _sanitize_reply(reply or "")[:200].replace("\n", " ")
    bullet = f"- [scheduled:{job.name}] {status} — {snippet}"
    # Try to append; if the note exists, append via last-line replacement.
    # If it doesn't exist, create it with the bullet.
    existing = edit_daily.func(date=today, old_str="", new_str=bullet, _cfg=cfg)
    if isinstance(existing, dict) and existing.get("skipped") == "rerun":
        # 历史重跑栅栏：run 轨迹不落 daily note（重跑不改写记忆）；归档仍在 logs/scheduled/。
        logger.info(
            "daily note write skipped (historical rerun fence)",
            job=job.name,
            as_of=existing.get("date"),
        )
        return
    if isinstance(existing, dict) and existing.get("error") == "empty_old_str":
        # Note already exists — append by replacing the header's trailing content.
        # Simplest: read, append, write (daily_notes doesn't have a pure append mode,
        # so we use the header line as the old_str anchor).
        from gacore.tools.daily_notes import read_daily

        content = read_daily.func(date=today, _cfg=cfg)
        if isinstance(content, str) and content:
            # Anchor on the last non-empty line.
            lines = [ln for ln in content.splitlines() if ln.strip()]
            if lines:
                anchor = lines[-1]
                edit_daily.func(date=today, old_str=anchor, new_str=anchor + "\n" + bullet, _cfg=cfg)


def _sync_episodic(cfg: Config, for_day: str | None) -> None:
    """Embed the day's daily note into the episodic vector table (best-effort).

    ``for_day`` may be None for one-off runs; such runs naturally target today. The
    daily note md stored under ``memory/daily/`` is the source of truth; this only adds
    vector rows in the separate episodic table — memory text is never mutated.
    """
    from gacore import vector_store

    day = (for_day or datetime.now(UTC).astimezone().date().isoformat())
    result = vector_store.sync_episodic_daily(cfg, day)
    logger.info("episodic embedded for day", day=day, lines=result.get("lines"), stored=result.get("stored"))


def _audit_delivered(cfg: Config, day: str) -> None:
    """投递后离线审计（spec 决策 2：只标记不阻断）；结果按版本落盘，v1 冻结 report_text。"""
    result = audit_report(cfg, day)
    write_audit(cfg, result)
    logger.info(
        "report audited",
        day=day,
        score=result.score,
        findings=len(result.findings),
        errors=sum(1 for f in result.findings if f.severity == "error"),
    )


def _seed_qa(cfg: Config, day: str, delivered: str) -> None:
    """把投递正文「想问你」节种入 qa 库（P3 spec §5.3）；正文无该节则无事发生。"""
    from gacore import qa_store

    bullets = [line.strip() for line in delivered.splitlines() if line.strip().startswith("- [想问你-")]
    if bullets:
        qa_store.seed_questions(cfg, day, bullets)


# QQ C2C 文本实测上限 ≥6000 UTF-8 字节（2026-10-25 三档探针 1740/3621/6021 均送达）；
# 日报典型 2-6K 字节，按字节计数切在 6000 内即单条送达，超长天仍优雅分段
_QQ_SEGMENT_BYTES: Final = 6000


def _split_for_qq(body: str, limit: int = _QQ_SEGMENT_BYTES) -> list[str]:
    """把日报正文切成 QQ 消息段：按 UTF-8 字节、行边界累积不腰斩行；多段时每段带〔日报 i/N〕标头。"""
    segments: list[str] = []
    cur: list[str] = []
    cur_bytes = 0
    for line in body.splitlines():
        add = len(line.encode("utf-8")) + 1
        if cur and cur_bytes + add > limit:
            segments.append("\n".join(cur))
            cur, cur_bytes = [], 0
        cur.append(line)
        cur_bytes += add
    if cur:
        segments.append("\n".join(cur))
    if len(segments) > 1:
        total = len(segments)
        return [f"〔日报 {i}/{total}〕\n{seg}" for i, seg in enumerate(segments, 1)]
    return segments


# QQ openid 为 32 位十六进制；known_users 里的占位残留（user-1/admin-1 等）不是合法目标
_QQ_OPENID_RE: Final = re.compile(r"^[0-9A-Fa-f]{32}$")


def _plain_for_qq(body: str) -> str:
    """剥掉 Markdown 强调标记：QQ 聊天不渲染 Markdown，`**加粗**` 与 `` `代码` `` 的符号会裸露成噪音。"""
    return body.replace("**", "").replace("`", "")


def _qq_targets() -> list[str]:
    """known users 里过滤出合法 openid 目标；占位条目跳过并计数。"""
    from gacore.langTrack.qq_push import load_known_users

    users = load_known_users()
    targets = [uid for uid in users if _QQ_OPENID_RE.match(uid)]
    skipped = len(users) - len(targets)
    if skipped:
        logger.info("qq push skipped placeholder targets", skipped=skipped)
    return targets


def _is_question_heading(line: str) -> bool:
    """`# 想问你` / `## 想问你` 都算（模型常把一级标题降级，不认会漏算）。"""
    stripped = line.strip()
    return stripped.startswith("#") and stripped.lstrip("#").strip() == "想问你"


def _qq_reply_guidance(body: str) -> str:
    """夜间正文推送的回复指引（3.0 决策 D-A：随报问）——正文带问题给答题话术，否则只留订正。"""
    if "- [想问你-" in body:
        return (
            "\n\n〔回复指引〕正文里的问题直接回 [想问你-1] 你的答案；"
            "要订正正文回「订正 …」。"
        )
    return "\n\n〔回复指引〕要订正正文回「订正 …」。"


def _push_daily_to_qq(cfg: Config, day: str, body: str) -> int:
    """日报正文分段推 QQ，想问你节**随报走**（3.0 决策 D-A，修订原决策 40 剥节口径）。

    推送成功即对当日开放问题 set_prompt_order + mark_pushed（asks=1）：[Qn]/[想问你-N]
    显式回答与裸回答当晚即刻生效；次日 08:30 的 daily-questions 只对仍未答的提醒（asks=2）。
    best-effort，绝不影响邮件。
    """
    import asyncio

    from gacore import qa_store
    from gacore.langTrack.qq_push import send_c2c

    targets = _qq_targets()
    if not targets:
        logger.info("daily qq push skipped: no valid users", day=day)
        return 0
    segments = _split_for_qq(_plain_for_qq(body).strip())
    if not segments or not any(seg.strip() for seg in segments):
        logger.info("daily qq push skipped: empty body", day=day)
        return 0
    segments[-1] += _qq_reply_guidance(body)
    sent_total = 0
    for seg in segments:
        try:
            result = asyncio.run(send_c2c(seg, targets, is_sandbox=False))
            sent_total += int(result.get("ok") or 0)
        except Exception as exc:  # noqa: BLE001 — 单段失败即止，避免半途轰炸
            logger.error(
                "daily qq push failed",
                day=day,
                segment=segments.index(seg) + 1,
                error_type=type(exc).__name__,
                stack_trace=str(exc),
            )
            break
    if sent_total:
        day_keys = [
            q["question_key"]
            for q in qa_store.open_questions(cfg)
            if q.get("day") == day
        ]
        if day_keys:
            qa_store.set_prompt_order(cfg, day_keys)
            qa_store.mark_pushed(cfg, day_keys)
            logger.info("daily qq questions touch recorded", day=day, keys=len(day_keys))
    logger.info("daily qq pushed", day=day, segments=len(segments), sent=sent_total)
    return sent_total


def _onboard_pack_path(cfg: Config) -> Path:
    """Return the onboard memory pack path (data/onboard_pack.json)."""
    return cfg.root / "data" / "onboard_pack.json"


def _load_active_qq_thread(cfg: Config) -> str:
    """Return the first active QQ thread id from data/qq_user_threads.json, if any."""
    path = cfg.root / "data" / "qq_user_threads.json"
    if not path.is_file():
        return ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(raw, dict):
        return ""
    for thread in raw.values():
        if isinstance(thread, str) and thread:
            return thread
    return ""


def _long_term_insight(cfg: Config) -> str:
    """Return the long-term persona text from memory/global_mem_insight.txt.

    Falls back to any memory/global_mem*.txt file when the insight file is absent.
    """
    path = cfg.memory_dir / "global_mem_insight.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace").strip()
    candidates = sorted(cfg.memory_dir.glob("global_mem*.txt"))
    for p in candidates:
        text = p.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return text
    return ""


def _long_term_anchor(cfg: Config) -> str:
    """Return the hand-curated stable persona anchor (memory/global_mem_anchor.txt).

    固定锚与编年史分离：身份类事实（生日/婚姻/居所等）不随时间衰减，但按日期追加的
    编年史无论从头部还是尾部取窗口，迟早都会把它们挤出去，因此单独存一份人工策展
    文件，摘要时无条件全量保留。本文件只由人工维护，自动写入方
    （memory_maintenance / memory_tools）不得追加。
    """
    path = cfg.memory_dir / "global_mem_anchor.txt"
    if path.is_file():
        text = path.read_text(encoding="utf-8", errors="replace")
        # "# " 开头的行为维护约定注释，只给人看，不注入画像
        return "\n".join(ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")).strip()
    return ""


def _summarize_long_term(text: str, limit_lines: int = 40) -> str:
    """Tail-window compact of the long-term chronicle: newest lines win.

    编年史按日期追加（最新在文件尾部，且对旧事实的修订也追加在尾部），头部截断
    会永久保留最旧版本、丢失全部新增（2026-10-04 v3.2 由"取前 N 行"修正为尾部窗口）。
    """
    if not text:
        return ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) <= limit_lines:
        return text
    return (
        "\n".join(lines[-limit_lines:])
        + f"\n（编年史共 {len(lines)} 行，以上为最近 {limit_lines} 行；完整内容见 memory/global_mem_insight.txt）"
    )


def _compact_long_term(anchor: str, text: str, max_chars: int, limit_lines: int = 40) -> str:
    """长期画像 compact：固定锚（全保留）+ 编年史尾部窗口，整体不超 max_chars（单一截断）。

    截断只发生在动态层最旧端（尾部窗口装不下时从其头部丢行），锚点永不被挤掉；
    尾注标注动态层实际覆盖的时间范围（按行首 [YYYY-MM-DD] 日期戳解析，无日期戳时省略）。
    """
    parts: list[str] = []
    if anchor:
        parts.append("〔固定锚〕\n" + anchor)
    if text:
        lines = [ln for ln in text.splitlines() if ln.strip()][-limit_lines:]  # 先按行数取尾窗
        used = len("\n\n".join(parts)) + (2 if parts else 0)
        budget = max_chars - used - 60  # 60 = 尾注预算
        dyn: list[str] = []
        size = 0
        for ln in reversed(lines):
            extra = len(ln) + (1 if dyn else 0)
            if size + extra > budget:
                break
            dyn.append(ln)
            size += extra
        if not dyn and lines and budget > 0:
            dyn = [lines[-1][:budget]]  # 末行自身超预算：字符级兜底，动态层不空
        dyn.reverse()
        if dyn:
            m_first, m_last = re.match(r"\[(\d{4}-\d{2}-\d{2})", dyn[0]), re.match(r"\[(\d{4}-\d{2}-\d{2})", dyn[-1])
            span = f"{m_first.group(1)} ~ {m_last.group(1)}" if m_first and m_last else ""
            head = f"（动态层取编年史尾部，已覆盖 {span}" if span else "（动态层取编年史尾部"
            parts.append("\n".join(dyn) + f"\n{head}；完整见 memory/global_mem_insight.txt）")
    if not parts:
        return ""
    return "\n\n".join(parts)


def _export_onboard_pack(cfg: Config) -> None:
    """Assemble and write data/onboard_pack.json after a successful daily-report run.

    The pack carries the recent N days of daily-note summaries plus the long-term
    persona, so the QQ frontend can inject "yesterday's memory" into the first
    message of the new day (see src/gacore/frontends/qq.py::_maybe_rollover).

    Same-name overwrite makes the export naturally idempotent. Raises on failure —
    callers wrap in try/except so a bad pack never blocks the report itself.
    """
    from gacore.tools.daily_notes import load_recent_daily_summaries

    days = cfg.rollover.recent_days
    daily_summary = load_recent_daily_summaries(cfg, days=days)
    insight_full = _long_term_insight(cfg)
    inject_full = cfg.rollover.inject_long_term_full
    # 与日报同口径：固定锚 + 编年史尾部窗口（新内容不再丢失）；inject_full 仍注入全文
    long_term_md = (
        insight_full
        if inject_full
        else _compact_long_term(_long_term_anchor(cfg), insight_full, max_chars=8000)
    )
    now = datetime.now(UTC).astimezone()
    date = now.date().isoformat()
    pack = {
        "date": date,
        "created_at": now.isoformat(timespec="seconds"),
        "source_job": "daily-report",
        "prev_thread_id": _load_active_qq_thread(cfg),
        "payload": {
            "daily_summary_md": daily_summary,
            "long_term_md": long_term_md,
            "inject_full": inject_full,
            "recent_days": days,
        },
    }
    path = _onboard_pack_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(pack, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="",
    )
    logger.info(
        "onboard pack exported for cross-day rollover",
        path=str(path),
        date=date,
        daily_days=days,
        inject_full=inject_full,
    )


def _resolve_email_recipient(job: Job, env: Mapping[str, str]) -> str:
    """Pick the email recipient: job.email_to, then SMTP_TO, then SMTP_USER (send to self)."""
    if job.email_to.strip():
        return job.email_to.strip()
    for key in ("SMTP_TO", "SMTP_USER"):
        value = env.get(key, "").strip()
        if value:
            return value
    return ""


# ---- 邮件正文 Markdown→HTML（2026-09-05，修复邮件显示裸 Markdown 源码）----
# 日报 reply 是结构化 Markdown（# 标题 / - bullet / **加粗**，prompt 已禁表格图片引用块）。
# 旧实现 html.escape 后塞 <pre> 等宽标签——手机邮箱里 #、**、- 全是裸字符，无任何排版。
# 这里做确定性子集转换：h1-h6 / 无序列表 / **加粗** / `行内码` / 段落；先转义再变换（XSS
# 安全），未识别行降级为段落，绝不抛异常。样式全部内联（邮箱客户端普遍剥离 <style> 块）。
_MD_HEADER_RE: Final = re.compile(r"^(#{1,6})\s+(.+)$")
_MD_BULLET_RE: Final = re.compile(r"^[-*+]\s+(.+)$")
_MD_BOLD_RE: Final = re.compile(r"\*\*(.+?)\*\*")
_MD_CODE_RE: Final = re.compile(r"`([^`\n]+?)`")

_EMAIL_CONTAINER_STYLE: Final = (
    "max-width:680px;margin:0 auto;padding:20px 16px;"
    "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
    "color:#1a1a1a;line-height:1.75;font-size:15px;"
)
_EMAIL_HEADER_STYLES: Final = {
    1: "font-size:19px;margin:24px 0 10px;padding-bottom:6px;border-bottom:2px solid #0aa2c0;color:#111;",
    2: "font-size:17px;margin:20px 0 8px;padding-bottom:5px;border-bottom:1px solid #0aa2c0;color:#222;",
    3: "font-size:15.5px;margin:16px 0 6px;color:#333;",
}
_EMAIL_HEADER_FALLBACK_STYLE: Final = "font-size:15px;margin:14px 0 6px;color:#333;"
_EMAIL_UL_STYLE: Final = "margin:6px 0 12px;padding-left:22px;"
_EMAIL_LI_STYLE: Final = "margin:5px 0;"
_EMAIL_P_STYLE: Final = "margin:8px 0;"
_EMAIL_CODE_STYLE: Final = (
    "background:#f2f3f5;padding:1px 5px;border-radius:4px;"
    "font-family:ui-monospace,Consolas,monospace;font-size:13px;"
)


def _md_inline(text: str) -> str:
    """行内变换：先 html.escape 再套 **加粗** / `行内码`——转义在前保证 XSS 安全。"""
    t = html.escape(text)
    t = _MD_BOLD_RE.sub(r"<b>\1</b>", t)
    t = _MD_CODE_RE.sub(rf"<code style='{_EMAIL_CODE_STYLE}'>\1</code>", t)
    return t


def _md_to_email_html(md: str) -> str:
    """把约束子集 Markdown（标题/bullet/加粗/行内码/段落）转成内联样式 HTML 块序列。"""
    blocks: list[str] = []
    bullets: list[str] = []

    def flush_bullets() -> None:
        if bullets:
            items = "".join(f"<li style='{_EMAIL_LI_STYLE}'>{b}</li>" for b in bullets)
            blocks.append(f"<ul style='{_EMAIL_UL_STYLE}'>{items}</ul>")
            bullets.clear()

    for raw_line in (md or "").splitlines():
        line = raw_line.strip()
        if not line:
            flush_bullets()
            continue
        m = _MD_HEADER_RE.match(line)
        if m:
            flush_bullets()
            level = len(m.group(1))
            style = _EMAIL_HEADER_STYLES.get(level, _EMAIL_HEADER_FALLBACK_STYLE)
            blocks.append(f"<h{level} style='{style}'>{_md_inline(m.group(2))}</h{level}>")
            continue
        m = _MD_BULLET_RE.match(line)
        if m:
            bullets.append(_md_inline(m.group(1)))
            continue
        flush_bullets()
        blocks.append(f"<p style='{_EMAIL_P_STYLE}'>{_md_inline(line)}</p>")
    flush_bullets()
    return "".join(blocks)


def _email_body_html(reply: str, error: str | None) -> str:
    """渲染日报邮件正文：Markdown 子集 → 内联样式 HTML（旧版是转义后 <pre> 裸文本）。"""
    status = f"<p style='color:#b00'><b>FAILED:</b> {html.escape(error)}</p>" if error else ""
    content = _md_to_email_html(reply) if (reply or "").strip() else "<p>(empty reply)</p>"
    return (
        "<!DOCTYPE html><html><body>"
        f"<div style='{_EMAIL_CONTAINER_STYLE}'>{status}{content}</div>"
        "</body></html>"
    )


def _deliver_email(job: Job, cfg: Config, reply: str, error: str | None, env: Mapping[str, str] | None = None, for_day: str | None = None) -> None:
    """Deliver the job's reply via send_email; never raises, logs the outcome.

    Recipient resolution and SMTP configuration follow send_email's rules (SMTP_* env
    vars); the only difference is the recipient defaults to SMTP_USER (send to self)
    when neither job.email_to nor SMTP_TO is set. A missing SMTP_USER / SMTP_PASSWORD
    is silently skipped with a warning — email is a best-effort channel, never fatal.

    For daily jobs, a trip-trajectory map (高德静态图, GCJ02) is rendered and inlined
    as an image (cid:photo0) when trips exist for the day; the reply body also gains a
    one-line 行程文字摘要 via trip_summary_text. A missing trajectory never blocks the
    email — it is an optional visual layer (C2).
    """
    from gacore.tools.email_tools import send_email

    resolved_env = dict(os.environ) if env is None else dict(env)
    recipient = _resolve_email_recipient(job, resolved_env)
    if not recipient:
        logger.warning(
            "deliver_email skipped: no recipient (job.email_to / SMTP_TO / SMTP_USER all empty)",
            job=job.name,
        )
        return

    # 轨迹图与行程文字：仅每日报告，数据天 = for_day or 今天
    traj_png: Path | None = None
    if _is_daily_job(job) and error is None:
        from gacore.langTrack import trajectory_map

        day = for_day or datetime.now(UTC).astimezone().date().isoformat()
        db = cfg.root / "data" / "langTrack.db"
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                traj_png = trajectory_map.render_day_trajectory(
                    conn, day, cfg.logs_dir / "trajectory" / f"{day}.png"
                )
                trip_text = trajectory_map.trip_summary_text(conn, day)
            finally:
                conn.close()
            if trip_text and reply:
                reply = reply.rstrip() + "\n\n## 当日行程\n" + trip_text
        except Exception as e:  # noqa: BLE001 — trajectory is optional, never break email
            logger.warning(
                "trajectory_map skipped in email deliver",
                job=job.name,
                error_type=type(e).__name__,
                stack_trace=str(e),
            )

    today = datetime.now(UTC).astimezone().date().isoformat()
    prefix = "[gacore][FAILED]" if error else "[gacore]"
    # C5 版本号：历史天（for_day != today）的每次真实发送都递增版本——首投 v1 无标记，
    # 之后重生成/修订重发为 v2/v3…（覆盖 rerun 与 QQ「确认重发」两条路径，集中在此
    # 单点）。当天例行投递不进版本序列，保持原样。
    version = 0
    if for_day and for_day != today and not _WEEK_ID_RE.match(for_day):
        try:
            from gacore.feedback import next_report_version

            version = next_report_version(cfg, for_day)
        except Exception as e:  # noqa: BLE001 — 版本计数失败不影响投递
            logger.warning("report version bump failed", date=for_day, error_type=type(e).__name__)
    day_label = f"{for_day}（重生成 v{version}）" if version >= 2 else (for_day or today)
    subject = f"{prefix} {job.name} · {day_label}"
    if version >= 2:
        try:
            from gacore.feedback import list_active_corrections

            n_corr = len(list_active_corrections(cfg, for_day))
        except Exception:  # noqa: BLE001 — 说明行失败不影响正文
            n_corr = 0
        reply = f"本版为 v{version} 重生成，依据 {n_corr} 条人工订正。\n\n{reply}"
    body = _email_body_html(reply, error)
    image_paths = [str(traj_png)] if traj_png is not None else None
    result = send_email.func(
        to=recipient,
        subject=subject,
        body=body,
        image_paths=image_paths,
        _env=resolved_env,
    )
    if isinstance(result, dict) and result.get("status") == "sent":
        logger.info("deliver_email sent", job=job.name, to=recipient, subject=subject)
    else:
        logger.warning("deliver_email failed", job=job.name, to=recipient, result=result)


def _deliver(job: Job, cfg: Config, reply: str, error: str | None, for_day: str | None = None) -> None:
    """Route the finished job's reply to its configured channel (deliver_to)."""
    if job.deliver_to == "email":
        _deliver_email(job, cfg, reply, error, for_day=for_day)
    elif job.deliver_to != "file":
        logger.warning(
            "deliver_to unsupported, falling back to file",
            job=job.name,
            deliver_to=job.deliver_to,
        )


def run_loop(
    cfg: Config | None = None,
    poll_interval: int = _POLL_INTERVAL_SECONDS,
    graph_runner: Callable[[str, Config, int], str | None] | None = None,
    max_iterations: int | None = None,
    clock: Callable[[], datetime] | None = None,
    stop_event: threading.Event | None = None,
) -> int:
    """Main scheduler loop: poll for due jobs, run them, persist state.

    Args:
        cfg: Runtime config; defaults to Config.default().
        poll_interval: Seconds between polls (default 30).
        graph_runner: Injection seam for tests; None uses the real graph.
        max_iterations: Stop after N polls (tests); None = run forever.
        clock: Time source override (tests); None = datetime.now().
        stop_event: Cooperative shutdown flag; the loop exits before the next poll
            once set. Production passes one from start.py: asyncio cannot cancel the
            worker thread, so graceful shutdown means setting this and awaiting the
            thread via its wrapping task.

    Returns:
        Number of jobs executed across all iterations.
    """
    resolved_cfg = cfg or Config.default()
    now_fn = clock or (lambda: datetime.now(UTC).astimezone())
    states = load_state(resolved_cfg)
    jobs_run = 0
    iterations = 0

    heartbeat = Heartbeat(
        "scheduler",
        root=run_dir(resolved_cfg.root),
        interval_sec=poll_interval,
    )
    heartbeat.start(poll_interval=poll_interval, max_iterations=max_iterations)
    failed = False
    try:
        now = now_fn()
        for job in load_jobs(resolved_cfg):
            state = states.get(job.name, JobState())
            nxt = next_run_time(job.schedule, state.last_run, now)
            logger.info(
                "scheduler job registered",
                job=job.name,
                type=job.type,
                schedule=job.schedule,
                next_run=nxt.isoformat(timespec="seconds") if nxt else None,
            )

        while (max_iterations is None or iterations < max_iterations) and not (
            stop_event is not None and stop_event.is_set()
        ):
            iterations += 1
            now = now_fn()
            jobs = load_jobs(resolved_cfg)
            heartbeat.beat(state="running", iteration=iterations, job_count=len(jobs))
            for job in jobs:
                state = states.get(job.name, JobState())
                if not is_due(job, state, now):
                    continue
                if job.type == "life":
                    future = LIFE_POOL.submit(run_life_tick_job, job, resolved_cfg)
                    if future is None:
                        logger.warning(
                            "life pool queue full, skipping this tick", job=job.name
                        )
                        continue
                    future.add_done_callback(_log_life_failure)
                    logger.info(
                        "Life tick dispatched",
                        job=job.name,
                        schedule=job.schedule,
                        now=now.isoformat(timespec="seconds"),
                    )
                    states[job.name] = JobState(
                        last_run=now.isoformat(timespec="seconds"),
                        run_count=state.run_count + 1,
                    )
                    save_state(resolved_cfg, states)
                    jobs_run += 1
                    continue
                if job.type == "proactive":
                    # Proactive jobs: extra window/cooldown gate, then dispatch to the
                    # single-worker PROACTIVE_POOL so the poll loop is never blocked by
                    # LLM generation or QQ network I/O.
                    if not proactive_due(job, state, now):
                        # Debug level on purpose: is_due stays true while the job waits for
                        # its window/cooldown, so this branch runs on every poll tick and an
                        # info log would flood the log with "not yet due" noise.
                        logger.debug(
                            "proactive job not due: window miss or cooldown",
                            job=job.name,
                            schedule=job.schedule,
                            now=now.isoformat(timespec="seconds"),
                        )
                        continue
                    # Shadow mode (V2 收尾): rehearse the new decision layer and log what it
                    # would do. It never sends and never raises; the real job below remains
                    # the only path that can reach the owner.
                    _log_outreach_shadow(resolved_cfg, job)
                    future = PROACTIVE_POOL.submit(run_proactive_job, job, resolved_cfg)
                    if future is None:
                        logger.warning(
                            "proactive pool queue full, skipping this tick",
                            job=job.name,
                            schedule=job.schedule,
                        )
                        continue
                    # L1: surface worker exceptions instead of letting the future die silently.
                    future.add_done_callback(_log_proactive_failure)
                    logger.info(
                        "Proactive job dispatched",
                        job=job.name,
                        schedule=job.schedule,
                        now=now.isoformat(timespec="seconds"),
                    )
                    states[job.name] = JobState(
                        last_run=now.isoformat(timespec="seconds"),
                        run_count=state.run_count + 1,
                    )
                    save_state(resolved_cfg, states)
                    jobs_run += 1
                    continue
                if job.type == "extract":
                    # KG extraction: deterministic, LLM-bearing but graph-free. Dispatch to its
                    # own single worker so a long extraction never blocks the poll loop, then
                    # persist last_run immediately so it does not refire on the next tick.
                    future = EXTRACT_POOL.submit(run_extract_job, job, resolved_cfg)
                    future.add_done_callback(_log_extract_failure)
                    logger.info(
                        "kg-extract job dispatched",
                        job=job.name,
                        schedule=job.schedule,
                        now=now.isoformat(timespec="seconds"),
                    )
                    states[job.name] = JobState(
                        last_run=now.isoformat(timespec="seconds"),
                        run_count=state.run_count + 1,
                    )
                    save_state(resolved_cfg, states)
                    jobs_run += 1
                    continue
                if job.type == "journal":
                    # Companion 两本日记：确定性投影 + 一次模型调用，投到独立单 worker，
                    # 立刻落 last_run 以免同一 tick 重复触发。
                    future = JOURNAL_POOL.submit(run_journal_job, job, resolved_cfg)
                    future.add_done_callback(_log_journal_failure)
                    logger.info(
                        "companion-journal job dispatched",
                        job=job.name,
                        schedule=job.schedule,
                        now=now.isoformat(timespec="seconds"),
                    )
                    states[job.name] = JobState(
                        last_run=now.isoformat(timespec="seconds"),
                        run_count=state.run_count + 1,
                    )
                    save_state(resolved_cfg, states)
                    jobs_run += 1
                    continue
                if job.type == "sync":
                    # 外部本地数据增量同步：独立 worker，不阻塞轮询；立即落 last_run。
                    future = SYNC_POOL.submit(run_sync_job, job, resolved_cfg)
                    future.add_done_callback(_log_sync_failure)
                    logger.info(
                        "life-sync job dispatched",
                        job=job.name,
                        schedule=job.schedule,
                        now=now.isoformat(timespec="seconds"),
                    )
                    states[job.name] = JobState(
                        last_run=now.isoformat(timespec="seconds"),
                        run_count=state.run_count + 1,
                    )
                    save_state(resolved_cfg, states)
                    jobs_run += 1
                    continue
                logger.info(
                    "Job due, firing",
                    job=job.name,
                    schedule=job.schedule,
                    now=now.isoformat(timespec="seconds"),
                )
                # run_job is synchronous and can take minutes; widen the staleness window
                # so a long report run is not mistaken for a dead scheduler.
                heartbeat.beat(
                    state="busy",
                    job=job.name,
                    job_type=job.type,
                    stale_after_sec=1800,
                )
                result = run_job(job, resolved_cfg, graph_runner=graph_runner)
                heartbeat.beat(
                    state="running",
                    last_job=job.name,
                    last_status="ok" if result.error is None else "error",
                )
                states[job.name] = JobState(
                    last_run=now.isoformat(timespec="seconds"),
                    run_count=state.run_count + 1,
                )
                save_state(resolved_cfg, states)
                jobs_run += 1
            if max_iterations is None:
                if stop_event is not None:
                    stop_event.wait(poll_interval)
                else:
                    time.sleep(poll_interval)
    except BaseException as exc:
        # 用 BaseException：SystemExit 之类会让线程静默死亡，若只捕 Exception，
        # finally 会把心跳写成 stopped —— 崩溃看起来像正常停机，正好错过告警。
        failed = True
        logger.exception("scheduler loop crashed", exc=exc, iterations=iterations, jobs_run=jobs_run)
        heartbeat.stop(
            state="error",
            error_type=type(exc).__name__,
            error_message=str(exc),
            iterations=iterations,
        )
        raise
    finally:
        if not failed:
            heartbeat.stop(iterations=iterations, jobs_run=jobs_run)

    return jobs_run


def on_scheduler_done(task: object, stop_event: threading.Event) -> None:
    """Done-callback for the scheduler task that wraps ``run_loop`` in start.py.

    Distinguishes the three terminal paths so a dead scheduler never disappears
    silently: external cancellation, crash (real traceback), and normal stop
    (``stop_event`` set by the shutdown path).
    """
    if getattr(task, "cancelled", lambda: False)():
        logger.info("Scheduler task cancelled")
        return
    exc = task.exception() if hasattr(task, "exception") else None
    if exc is not None:
        logger.exception("Scheduler task died", exc=exc)
    elif stop_event.is_set():
        logger.info("Scheduler task stopped")
    else:
        logger.warning("Scheduler task exited unexpectedly")


def main() -> None:
    """CLI entry point: load .env, run the scheduler loop forever (Ctrl-C to stop)."""
    load_dotenv()
    cfg = Config.default()
    init_tracing(cfg)
    logger.info("Scheduler starting", poll_interval=_POLL_INTERVAL_SECONDS)
    try:
        run_loop(cfg=cfg)
    except KeyboardInterrupt:
        logger.info("Scheduler stopped by user")
    finally:
        shutdown_tracing()


__all__ = (
    "EXTRACT_POOL",
    "Job",
    "JobState",
    "ScheduleResult",
    "is_due",
    "load_jobs",
    "load_state",
    "main",
    "next_run_time",
    "on_scheduler_done",
    "run_extract_job",
    "run_job",
    "run_loop",
    "save_state",
)
