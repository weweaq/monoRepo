"""无摄像头环境的感知实现：恒定"有人、未知身份"。"""

from __future__ import annotations

import time

from ..ports import PresenceEvent


class NullPerception:
    def poll(self) -> PresenceEvent | None:
        return PresenceEvent(
            present=True,
            identity="unknown",
            confidence=1.0,
            ts_ms=int(time.time() * 1000),
        )
