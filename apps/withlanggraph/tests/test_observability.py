"""Tests for optional Arize Phoenix/OpenInference tracing wiring."""

from __future__ import annotations

import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest

from gacore import observability
from gacore.config import Config


@pytest.fixture(autouse=True)
def _reset_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability, "_initialized", False)
    monkeypatch.setattr(observability, "_failed", False)
    monkeypatch.setattr(observability, "_tracer_provider", None)


def test_config_parses_phoenix_env() -> None:
    cfg = Config.from_env(
        {
            "PHOENIX_ENABLED": "1",
            "PHOENIX_ENDPOINT": "http://127.0.0.1:7007/v1/traces",
            "PHOENIX_PROJECT_NAME": "demo-project",
        }
    )
    assert cfg.phoenix_enabled is True
    assert cfg.phoenix_endpoint == "http://127.0.0.1:7007/v1/traces"
    assert cfg.phoenix_project_name == "demo-project"


def test_phoenix_defaults_disabled() -> None:
    cfg = Config.from_env({})
    assert cfg.phoenix_enabled is False
    assert cfg.phoenix_endpoint == "http://127.0.0.1:6006/v1/traces"
    assert cfg.phoenix_project_name == "withlanggraph"


def test_disabled_tracing_is_noop(tmp_path: Path) -> None:
    assert observability.init_tracing(Config.for_tests(tmp_path)) is False


def test_enabled_tracing_registers_phoenix_and_langchain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = replace(
        Config.for_tests(tmp_path),
        phoenix_enabled=True,
        phoenix_endpoint="http://127.0.0.1:6006/v1/traces",
        phoenix_project_name="test-project",
    )

    calls: dict = {}
    provider_state = {"flushed": False, "shutdown": False}

    class _FakeProvider:
        def force_flush(self, timeout_millis: int = 5000) -> None:
            provider_state["flushed"] = True
            provider_state["timeout_millis"] = timeout_millis

        def shutdown(self) -> None:
            provider_state["shutdown"] = True

    fake_provider = _FakeProvider()

    fake_phoenix = types.ModuleType("phoenix")
    fake_otel = types.ModuleType("phoenix.otel")

    def fake_register(**kwargs):
        calls["register"] = kwargs
        return fake_provider

    fake_otel.register = fake_register
    fake_phoenix.otel = fake_otel

    fake_oi = types.ModuleType("openinference")
    fake_inst = types.ModuleType("openinference.instrumentation")
    fake_langchain = types.ModuleType("openinference.instrumentation.langchain")

    class _FakeLangChainInstrumentor:
        def instrument(self, **kwargs):
            calls["instrument"] = kwargs

    fake_langchain.LangChainInstrumentor = _FakeLangChainInstrumentor
    for name, mod in {
        "phoenix": fake_phoenix,
        "phoenix.otel": fake_otel,
        "openinference": fake_oi,
        "openinference.instrumentation": fake_inst,
        "openinference.instrumentation.langchain": fake_langchain,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    assert observability.init_tracing(cfg) is True
    # Idempotent second call must not re-register.
    assert observability.init_tracing(cfg) is True
    assert calls["register"] == {
        "project_name": "test-project",
        "endpoint": "http://127.0.0.1:6006/v1/traces",
        "batch": True,
        "set_global_tracer_provider": True,
        "auto_instrument": False,
        "verbose": False,
    }
    assert calls["instrument"] == {"tracer_provider": fake_provider}

    observability.shutdown_tracing()
    assert provider_state == {"flushed": True, "shutdown": True, "timeout_millis": 5000}


def test_missing_instrumentation_fails_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = replace(Config.for_tests(tmp_path), phoenix_enabled=True)
    # Force the optional import to fail even when the packages are installed.
    for name in (
        "phoenix",
        "phoenix.otel",
        "openinference",
        "openinference.instrumentation",
        "openinference.instrumentation.langchain",
    ):
        monkeypatch.setitem(sys.modules, name, None)
    assert observability.init_tracing(cfg) is False
