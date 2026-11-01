"""轮询 sidecar 的 loopback HTTP 契约，做身份稳定化（去抖）。"""

from __future__ import annotations

import json
import logging
import time
import urllib.request

from ..ports import PresenceEvent

logger = logging.getLogger(__name__)


class HttpPerception:
    def __init__(
        self,
        endpoint: str,
        timeout_seconds: float = 2.0,
        stable_polls: int = 2,
        clock=time.time,
    ) -> None:
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._stable_polls = max(1, stable_polls)
        self._clock = clock
        self._last_key: str | None | object = object()
        self._stable = 0

    def poll(self) -> PresenceEvent | None:
        payload = self._fetch()
        if payload is None:
            self._last_key = object()
            self._stable = 0
            return None

        present = bool(payload.get("present"))
        identity = payload.get("identity") if present else None
        key = identity if identity is not None else "__absent__"

        if key == self._last_key:
            self._stable += 1
        else:
            self._last_key = key
            self._stable = 1
        if self._stable < self._stable_polls:
            return None

        return PresenceEvent(
            present=present,
            identity=identity,
            confidence=float(payload.get("confidence") or 0.0),
            ts_ms=int(payload.get("ts_ms") or self._clock() * 1000),
            faces=int(payload.get("faces") or 1),
        )

    def _fetch(self) -> dict | None:
        try:
            with urllib.request.urlopen(self._endpoint, timeout=self._timeout) as response:
                if getattr(response, "status", 200) != 200:
                    return None
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # sidecar 未启动/超时/坏 JSON 一律降级
            logger.warning("deskpet.perception: sidecar unavailable: %s", type(exc).__name__)
            return None
