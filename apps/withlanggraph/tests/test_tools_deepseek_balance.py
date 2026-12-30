"""Tests for gacore.tools.deepseek_balance — fully mocked HTTP, no real network."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Self

import httpx
import pytest

from gacore.tools import TOOL_NAMES, build_tool_list

_balance_module = importlib.import_module("gacore.tools.deepseek_balance")
_URL = "https://api.deepseek.com/user/balance"
_PAYLOAD = {
    "is_available": True,
    "balance_infos": [
        {
            "currency": "CNY",
            "total_balance": "15.94",
            "granted_balance": "0.00",
            "topped_up_balance": "15.94",
        }
    ],
}


class FakeClient:
    """Minimal httpx.Client stand-in usable as a context manager and recording the request."""

    def __init__(self, response: httpx.Response | None = None, error: Exception | None = None) -> None:
        self._response = response
        self._error = error
        self.kwargs: dict[str, object] = {}
        self.request: tuple[str, dict[str, object]] | None = None
        self.closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True
        return None

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        self.request = (url, kwargs)
        if self._error is not None:
            raise self._error
        if self._response is None:
            raise AssertionError("FakeClient needs a response or an error")
        return self._response


def make_factory(client: FakeClient) -> Callable[..., FakeClient]:
    """Return a client factory that records construction kwargs and hands back the fake."""

    def factory(**kwargs: object) -> FakeClient:
        client.kwargs = kwargs
        return client

    return factory


def _response(status_code: int = 200, **kwargs: object) -> httpx.Response:
    request = httpx.Request("GET", _URL)
    return httpx.Response(status_code, request=request, **kwargs)


@pytest.mark.parametrize(
    "base_url",
    [
        None,
        "",
        "https://api.deepseek.com",
        "https://api.deepseek.com/",
        "https://api.deepseek.com/v1",
        "https://api.deepseek.com/v1/",
    ],
)
def test_balance_url_normalizes_chat_base_url(base_url: str | None) -> None:
    assert _balance_module._balance_url(base_url) == _URL


def test_balance_url_keeps_non_v1_base_path() -> None:
    assert _balance_module._balance_url("https://proxy.example/deepseek") == (
        "https://proxy.example/deepseek/user/balance"
    )


def test_query_balance_success_parses_wallets_and_sends_bearer_header() -> None:
    given = _response(200, json=_PAYLOAD)
    client = FakeClient(response=given)

    when = _balance_module._query_balance(
        api_key="sk-test-key",
        base_url="https://api.deepseek.com/v1",
        client_factory=make_factory(client),
    )

    assert when["is_available"] is True
    assert when["balances"] == _PAYLOAD["balance_infos"]
    assert isinstance(when["checked_at"], str)
    assert when["checked_at"].endswith("+08:00")
    assert client.request is not None
    url, request_kwargs = client.request
    assert url == _URL
    headers = request_kwargs["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "Bearer sk-test-key"
    assert client.kwargs["timeout"] == 10.0
    assert client.kwargs["follow_redirects"] is False
    assert client.closed is True


def test_query_balance_returns_error_dict_for_http_401() -> None:
    client = FakeClient(response=_response(401, json={"error": {"message": "unauthorized"}}))

    when = _balance_module._query_balance(
        api_key="sk-test-key", base_url=None, client_factory=make_factory(client)
    )

    assert when["error"] == "http_error"
    assert when["status_code"] == 401
    assert "DEEPSEEK_API_KEY" in when["message"]
    assert "sk-test-key" not in str(when)


def test_query_balance_returns_error_dict_for_network_failure() -> None:
    client = FakeClient(error=httpx.ConnectError("connection refused"))

    when = _balance_module._query_balance(
        api_key="sk-test-key", base_url=None, client_factory=make_factory(client)
    )

    assert when["error"] == "request_failed"
    assert "sk-test-key" not in str(when)


def test_query_balance_returns_error_dict_for_non_json_body() -> None:
    client = FakeClient(response=_response(200, content=b"not-json", headers={"content-type": "application/json"}))

    when = _balance_module._query_balance(
        api_key="sk-test-key", base_url=None, client_factory=make_factory(client)
    )

    assert when == {"error": "invalid_response", "message": "DeepSeek 余额接口返回了无法识别的数据"}


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"balance_infos": []},
        {"is_available": True},
        {"is_available": "yes", "balance_infos": []},
        {"is_available": True, "balance_infos": "oops"},
        {"is_available": True, "balance_infos": [{"currency": "CNY"}]},
        {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": 1}]},
    ],
)
def test_query_balance_rejects_malformed_payload(payload: object) -> None:
    client = FakeClient(response=_response(200, json=payload))

    when = _balance_module._query_balance(
        api_key="sk-test-key", base_url=None, client_factory=make_factory(client)
    )

    assert when["error"] == "invalid_response"


def test_query_balance_accepts_multiple_currencies() -> None:
    payload = {
        "is_available": False,
        "balance_infos": [
            {"currency": "CNY", "total_balance": "0.00", "granted_balance": "0.00", "topped_up_balance": "0.00"},
            {"currency": "USD", "total_balance": "1.5", "granted_balance": "0.5", "topped_up_balance": "1.0"},
        ],
    }
    client = FakeClient(response=_response(200, json=payload))

    when = _balance_module._query_balance(
        api_key="sk-test-key", base_url=None, client_factory=make_factory(client)
    )

    assert when["is_available"] is False
    assert [row["currency"] for row in when["balances"]] == ["CNY", "USD"]


def test_tool_without_api_key_returns_missing_api_key_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    when = _balance_module.deepseek_balance.invoke({})

    assert when == {"error": "missing_api_key", "message": "DEEPSEEK_API_KEY 未配置，无法查询 DeepSeek 余额"}


def test_tool_reads_credentials_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, str | None] = {}
    canned = {"is_available": True, "balances": [], "checked_at": "2026-12-30T20:00:00+08:00"}

    def fake_query(*, api_key: str, base_url: str | None = None) -> dict[str, object]:
        captured["api_key"] = api_key
        captured["base_url"] = base_url
        return canned

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setattr(_balance_module, "_query_balance", fake_query)

    when = _balance_module.deepseek_balance.invoke({})

    assert when == canned
    assert captured == {"api_key": "sk-from-env", "base_url": "https://api.deepseek.com/v1"}


def test_deepseek_balance_is_registered_with_no_arguments() -> None:
    assert "deepseek_balance" in TOOL_NAMES
    tools = {tool.name: tool for tool in build_tool_list(None)}

    assert tools["deepseek_balance"].args_schema.model_json_schema()["properties"] == {}
