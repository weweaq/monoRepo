"""小度语音摘要：读取 family-board 状态 → 生成 ≤500 字摘要 → 调官方 MCP 播报。

token 与设备授权由本机 ``mcporter`` 管理，不进入仓库或数据库。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import date
from typing import Any

from .server import DEFAULT_DB_PATH, build_state

MAX_SPEAK_CHARS = 500
_SOON_DAYS = 3


class VoiceError(RuntimeError):
    """语音摘要生成或 MCP 调用失败。"""


def _pretty_date(value: str) -> str:
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        return ""
    return f"{day.month}月{day.day}日"


def _who(item: dict[str, Any], names: dict[Any, str]) -> str:
    if item.get("assignee_id") is None:
        return "全家"
    return names.get(item["assignee_id"]) or "未指定"


def _candidates(state: dict[str, Any]) -> list[tuple[tuple[int, int, int, Any], str]]:
    """返回 ``(排序键, 口播文本)``，只含临近/过期的项目。"""
    items = list(state.get("items") or [])
    names = {m.get("id"): str(m.get("name") or "") for m in state.get("members") or []}
    out: list[tuple[tuple[int, int, int, Any], str]] = []

    for item in items:
        if item.get("kind") != "fridge":
            continue
        expiry = item.get("expiry") or {}
        exp_state = expiry.get("state")
        days = expiry.get("days")
        if exp_state not in ("expired", "today", "soon") or not isinstance(days, int):
            continue
        title = str(item.get("title") or "")
        if exp_state == "expired":
            text = f"{title}已过期{-days}天"
            rank = 0
        elif exp_state == "today":
            text = f"{title}今天到期"
            rank = 1
        else:
            text = f"{title}还有{days}天到期"
            rank = 2
        out.append(((rank, days, 0, item.get("id", 0)), text))

    for item in items:
        if item.get("kind") != "task" or item.get("status") != "todo":
            continue
        due = item.get("due") or {}
        due_state = due.get("state")
        days = due.get("days")
        if due_state not in ("overdue", "today", "upcoming") or not isinstance(days, int):
            continue
        if due_state == "upcoming" and not (0 < days <= _SOON_DAYS):
            continue
        title = str(item.get("title") or "")
        who = _who(item, names)
        if due_state == "overdue":
            text = f"{title}，{who}负责，已逾期{-days}天"
            rank = 0
        elif due_state == "today":
            text = f"{title}，{who}负责，今天截止"
            rank = 1
        else:
            text = f"{title}，{who}负责，{days}天后截止"
            rank = 2
        out.append(((rank, days, 1, item.get("id", 0)), text))

    out.sort(key=lambda pair: pair[0])
    return out


def _counts_sentence(state: dict[str, Any]) -> list[str]:
    items = list(state.get("items") or [])
    fridges = [i for i in items if i.get("kind") == "fridge"]
    tasks = [i for i in items if i.get("kind") == "task" and i.get("status") == "todo"]
    fstates = [(i.get("expiry") or {}).get("state") for i in fridges]
    dstates = [(i.get("due") or {}).get("state") for i in tasks]

    parts: list[str] = []
    if fridges:
        parts.append(
            f"冰箱共{len(fridges)}样，已过期{fstates.count('expired')}样，"
            f"今天到期{fstates.count('today')}样，1到3天内到期{fstates.count('soon')}样。"
        )
    else:
        parts.append("冰箱没有记录。")

    if tasks:
        tasks_soon = 0
        for item in tasks:
            due = item.get("due") or {}
            days = due.get("days")
            if due.get("state") == "upcoming" and isinstance(days, int) and 0 < days <= _SOON_DAYS:
                tasks_soon += 1
        parts.append(
            f"待办共{len(tasks)}条，已逾期{dstates.count('overdue')}条，"
            f"今天截止{dstates.count('today')}条，1到3天内到期{tasks_soon}条。"
        )
    else:
        parts.append("没有未完成的待办。")
    return parts


def build_voice_summary(state: dict[str, Any], *, limit: int = MAX_SPEAK_CHARS) -> str:
    """把 ``build_state`` 的结果压成适合口播的短摘要，保证字符数不超过 limit。"""
    if limit < 1:
        raise ValueError("limit 必须为正整数")
    intro = "家庭看板"
    pretty = _pretty_date(str(state.get("today") or ""))
    if pretty:
        intro += f"，{pretty}"
    intro += "。"

    items = list(state.get("items") or [])
    if not items:
        empty = intro + "目前没有待办，冰箱里也没有记录。"
        return empty[:limit]

    head = intro + "".join(_counts_sentence(state))
    candidates = _candidates(state)

    def render(shown: int, omitted: int) -> str:
        text = head
        if shown:
            text += "需要优先留意：" + "；".join(p[1] for p in candidates[:shown]) + "。"
        elif not candidates:
            text += "目前没有紧急事项。"
        if omitted:
            text += f"另有{omitted}项未播报，请打开家庭看板查看。"
        return text

    for shown in range(len(candidates), -1, -1):
        text = render(shown, len(candidates) - shown)
        if len(text) <= limit:
            return text
    return "家庭看板有提醒，请打开查看。"[:limit]


def _extract_payload_text(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    if isinstance(payload, list):
        return "\n".join(_extract_payload_text(p) for p in payload if p is not None)
    if isinstance(payload, dict):
        content = payload.get("content")
        if isinstance(content, list):
            texts = [str(c.get("text") or "") for c in content if isinstance(c, dict)]
            return "\n".join(t for t in texts if t)
        if "text" in payload:
            return str(payload["text"])
    return ""


def _call_mcporter(tool: str, args: list[str], *, timeout: int = 60) -> Any:
    exe = shutil.which("mcporter")
    if exe is None:
        raise VoiceError("未找到 mcporter；请先安装并按 README 完成小度 MCP 授权")
    cmd = [exe, "call", f"xiaodu.{tool}", *args, "--output", "json"]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VoiceError(f"调用 mcporter 失败：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise VoiceError(f"mcporter 调用失败（退出码 {proc.returncode}）：{detail[-400:]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise VoiceError(f"mcporter 返回的不是 JSON：{proc.stdout[:200]}") from exc


def _device_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [d for d in payload if isinstance(d, dict)]
    if isinstance(payload, dict) and "cuid" in payload:
        return [payload]
    text = _extract_payload_text(payload)
    if text:
        try:
            return _device_list(json.loads(text))
        except json.JSONDecodeError:
            pass
    raise VoiceError("无法从 mcporter 返回中解析小度设备列表")


def select_online_device(devices: list[dict[str, Any]], name: str | None = None) -> dict[str, Any]:
    online = [d for d in devices if d.get("online_status", True)]
    matches = [d for d in online if not name or d.get("device_name") == name]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        names = "、".join(str(d.get("device_name") or "?") for d in online) or "无"
        raise VoiceError(f"没有找到在线的匹配设备（在线：{names}）")
    names = "、".join(str(d.get("device_name") or "?") for d in matches)
    raise VoiceError(f"有多台在线设备（{names}），请用 --device 指定设备名")


def speak_text(text: str, *, device: str | None = None, timeout: int = 90) -> str:
    """通过已授权的小度 MCP 播报文本，返回接口文本。超过 500 字直接拒绝。"""
    text = str(text or "").strip()
    if not text:
        raise VoiceError("播报文本不能为空")
    if len(text) > MAX_SPEAK_CHARS:
        raise VoiceError(f"播报文本 {len(text)} 字，超过小度上限 {MAX_SPEAK_CHARS} 字")
    devices = _device_list(_call_mcporter("list_user_devices", []))
    target = select_online_device(devices, device)
    payload = _call_mcporter(
        "xiaodu_speak",
        [f"text={text}", f"cuid={target['cuid']}", f"client_id={target['client_id']}"],
        timeout=timeout,
    )
    result = _extract_payload_text(payload)
    if isinstance(payload, dict) and payload.get("isError"):
        raise VoiceError(f"小度播报失败：{result or '未知错误'}")
    if "文本发送成功" not in result:
        raise VoiceError(f"小度播报失败：{result or '无返回文本'}")
    return result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="family-board-voice",
        description="把 family-board 的今日摘要交给小度语音播报（或 --dry-run 只打印）。",
    )
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="family-board SQLite 路径")
    parser.add_argument("--text", help="直接播报这段文字（最多 500 字），不读取看板")
    parser.add_argument("--device", help="小度设备名；多台在线时必须指定")
    parser.add_argument("--dry-run", action="store_true", help="只生成/打印文本，不调用小度")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.text is not None:
            text = args.text.strip()
        else:
            text = build_voice_summary(build_state(args.db))
        if args.dry_run:
            print(text)
            return 0
        speak_text(text, device=args.device)
    except VoiceError as exc:
        print(f"family-board-voice: {exc}", file=sys.stderr)
        return 2
    print(f"小度语音播报已发送（{len(text)} 字）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
