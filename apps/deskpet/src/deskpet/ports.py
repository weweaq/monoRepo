"""感知、上下文与表达端口。UI 与状态机只通过这些协议交互。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class PresenceEvent:
    present: bool
    identity: str | None
    confidence: float
    ts_ms: int
    faces: int = 1


class PerceptionSource(Protocol):
    def poll(self) -> PresenceEvent | None:
        """返回 None 表示本次无有效信息（sidecar 超时/未启动）。"""
        ...


class ContextProvider(Protocol):
    def snapshot(self) -> dict[str, Any]:
        """预留：Companion 投影、langTrack 摘要、其它软件状态。"""
        ...


class SpeechSource(Protocol):
    def line_for(self, identity: str, reason: str) -> str | None:
        """预留：MVP 用模板实现，V2 换 LLM 实现。"""
        ...
