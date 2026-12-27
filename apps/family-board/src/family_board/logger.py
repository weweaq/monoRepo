"""JSONL logger: one JSON object per line, file + optional stdout stream, secrets masked."""

from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parents[2]
DEFAULT_LOG_DIR = APP_DIR / "logs"

_SENSITIVE_WORDS = ("api_key", "apikey", "password", "token", "secret", "email", "phone", "authorization")

try:
    from zoneinfo import ZoneInfo

    _CST = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - Windows without tzdata
    _CST = timezone(timedelta(hours=8))


def _mask(value: Any) -> Any:
    if isinstance(value, dict):
        masked: dict[Any, Any] = {}
        for key, item in value.items():
            if any(word in str(key).lower() for word in _SENSITIVE_WORDS):
                masked[key] = "***"
            else:
                masked[key] = _mask(item)
        return masked
    if isinstance(value, list | tuple):
        return [_mask(item) for item in value]
    return value


class JsonlLogger:
    def __init__(
        self,
        log_dir: str | Path | None = None,
        *,
        stream: Any = "",
        runstamp: str | None = None,
    ) -> None:
        base = Path(log_dir) if log_dir is not None else DEFAULT_LOG_DIR
        stamp = runstamp or datetime.now(_CST).strftime("%Y-%m-%d-%H%M%S")
        self.run_dir = base / stamp
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.run_dir / "app.jsonl"
        self._stream = sys.stdout if stream == "" else stream
        if self._stream is not None:
            try:
                self._stream.reconfigure(encoding="utf-8")
            except (AttributeError, ValueError, OSError):
                pass
        self._lock = threading.Lock()

    def log(
        self,
        level: str,
        module: str,
        message: str,
        context: Any = None,
        *,
        error_type: str | None = None,
        stack_trace: str | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "timestamp": datetime.now(_CST).isoformat(timespec="seconds"),
            "level": level,
            "module": module,
            "message": message,
        }
        if context is not None:
            record["context"] = _mask(context)
        if error_type is not None:
            record["error_type"] = error_type
        if stack_trace is not None:
            record["stack_trace"] = stack_trace
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            stream = self._stream
            if stream is not None:
                try:
                    stream.write(line + "\n")
                    stream.flush()
                except (OSError, ValueError):
                    pass
