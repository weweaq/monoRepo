"""Optional Arize Phoenix tracing for gacore (OpenTelemetry + OpenInference).

Phoenix is a local, self-hosted LLM trace viewer. This module only wires
OpenTelemetry when ``PHOENIX_ENABLED=1``; when disabled (the default) it imports
neither Phoenix nor OpenTelemetry, so the runtime dependency stays optional.

Dependencies (installed in the mono venv):
    arize-phoenix-otel
    openinference-instrumentation-langchain

Environment:
    PHOENIX_ENABLED=1
    PHOENIX_ENDPOINT=http://127.0.0.1:6006/v1/traces
    PHOENIX_PROJECT_NAME=withlanggraph
"""

from __future__ import annotations

import atexit
import threading
from typing import TYPE_CHECKING

from gacore.jsonl_logger import get_logger

if TYPE_CHECKING:
    from gacore.config import Config

logger = get_logger("observability")

_lock = threading.Lock()
_initialized = False
_failed = False
_tracer_provider = None


def init_tracing(cfg: Config | None = None) -> bool:
    """Initialize OpenInference LangChain instrumentation for Phoenix.

    Idempotent and fail-open: missing/unavailable dependencies or exporter errors
    are logged and never block the bot or scheduler. Returns True when tracing is
    active (or was already initialized), False when disabled or unavailable.
    """
    global _initialized, _failed, _tracer_provider

    with _lock:
        if _initialized:
            return True
        if _failed:
            return False
        if cfg is None:
            from gacore.config import Config

            cfg = Config.default()
        if not cfg.phoenix_enabled:
            logger.info("phoenix tracing disabled (PHOENIX_ENABLED=0)")
            return False
        try:
            from openinference.instrumentation.langchain import LangChainInstrumentor
            from phoenix.otel import register
        except Exception as exc:  # noqa: BLE001 - optional dependency, never break startup
            _failed = True
            logger.warning(
                "phoenix tracing unavailable: install arize-phoenix-otel and "
                "openinference-instrumentation-langchain",
                error=str(exc),
            )
            return False
        try:
            # Batch processor keeps span export off the LLM/tool hot path; the
            # provider is flushed on graceful shutdown and atexit. Verbose output is
            # suppressed so the JSON app log stays clean.
            provider = register(
                project_name=cfg.phoenix_project_name,
                endpoint=cfg.phoenix_endpoint,
                batch=True,
                set_global_tracer_provider=True,
                auto_instrument=False,
                verbose=False,
            )
            LangChainInstrumentor().instrument(tracer_provider=provider)
        except Exception as exc:  # noqa: BLE001
            _failed = True
            logger.warning("phoenix tracing init failed", error=str(exc))
            return False
        _tracer_provider = provider
        _initialized = True
        atexit.register(shutdown_tracing)
        logger.info(
            "phoenix tracing enabled",
            endpoint=cfg.phoenix_endpoint,
            project=cfg.phoenix_project_name,
        )
        return True


def shutdown_tracing() -> None:
    """Flush and shut down the tracer provider; safe to call at any time."""
    global _tracer_provider
    with _lock:
        provider = _tracer_provider
        _tracer_provider = None
    if provider is None:
        return
    try:
        provider.force_flush(timeout_millis=5000)
    except Exception:  # noqa: BLE001
        pass
    try:
        provider.shutdown()
    except Exception:  # noqa: BLE001
        pass


__all__ = ("init_tracing", "shutdown_tracing")
