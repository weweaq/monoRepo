"""MVP 的空上下文；V2 接 Companion 投影与 langTrack 摘要。"""

from __future__ import annotations

from typing import Any


class NullContext:
    def snapshot(self) -> dict[str, Any]:
        return {}
