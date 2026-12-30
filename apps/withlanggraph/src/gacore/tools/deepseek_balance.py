"""DeepSeek account balance tool for gacore: a read-only wallet lookup.

The QQ frontend binds every tool in gacore.tools into the agent, so this tool lets
the model answer "DeepSeek 还有多少钱 / 余额多少" from the live account instead of
guessing. It reuses the same .env DeepSeek credentials as the chat model:

    GET {DEEPSEEK_BASE_URL}/user/balance
    Authorization: Bearer {DEEPSEEK_API_KEY}

The API key is sent only to that endpoint and never returned, logged, or placed in
an error message. Configuration, network and response failures come back as an
error dict, matching the other I/O tools in this package (never raise into the
graph).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Final, TypedDict

import httpx
from langchain_core.tools import tool

_TZ: Final = timezone(timedelta(hours=8))
_DEFAULT_BASE_URL: Final = "https://api.deepseek.com"
_TIMEOUT_SECONDS: Final = 10.0


class BalanceRow(TypedDict):
    """One currency wallet returned by GET /user/balance."""

    currency: str
    total_balance: str
    granted_balance: str
    topped_up_balance: str


class DeepseekBalanceResult(TypedDict):
    """Successful balance lookup: availability flag, wallet rows, and query time."""

    is_available: bool
    balances: list[BalanceRow]
    checked_at: str


class DeepseekBalanceError(TypedDict, total=False):
    """Failed lookup: a stable error tag, a readable message, optional HTTP status."""

    error: str
    message: str
    status_code: int


def _balance_url(base_url: str | None) -> str:
    """Return the balance endpoint for a DeepSeek OpenAI-compatible base URL.

    DEEPSEEK_BASE_URL is also given to ChatOpenAI and commonly ends in /v1, while
    the account endpoint lives at the origin root (https://api.deepseek.com/user/balance).
    """
    base = (base_url or _DEFAULT_BASE_URL).strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return f"{base}/user/balance"


def _invalid_response() -> DeepseekBalanceError:
    return {"error": "invalid_response", "message": "DeepSeek 余额接口返回了无法识别的数据"}


def _parse_balance(payload: object) -> DeepseekBalanceResult | DeepseekBalanceError:
    """Project the official response into the compact balance row shape."""
    if not isinstance(payload, dict):
        return _invalid_response()
    available = payload.get("is_available")
    infos = payload.get("balance_infos")
    if not isinstance(available, bool) or not isinstance(infos, list):
        return _invalid_response()
    balances: list[BalanceRow] = []
    for item in infos:
        if not isinstance(item, dict):
            return _invalid_response()
        currency = item.get("currency")
        total = item.get("total_balance")
        granted = item.get("granted_balance")
        topped_up = item.get("topped_up_balance")
        if not all(isinstance(value, str) for value in (currency, total, granted, topped_up)):
            return _invalid_response()
        balances.append(
            {
                "currency": currency,
                "total_balance": total,
                "granted_balance": granted,
                "topped_up_balance": topped_up,
            }
        )
    return {
        "is_available": available,
        "balances": balances,
        "checked_at": datetime.now(_TZ).isoformat(timespec="seconds"),
    }


def _query_balance(
    *,
    api_key: str,
    base_url: str | None = None,
    client_factory: Callable[..., httpx.Client] = httpx.Client,
) -> DeepseekBalanceResult | DeepseekBalanceError:
    """Call DeepSeek GET /user/balance; expected I/O failures become error dicts."""
    url = _balance_url(base_url)
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    try:
        with client_factory(timeout=_TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        hint = "，请检查 DEEPSEEK_API_KEY 是否有效" if status in (401, 403) else ""
        return {
            "error": "http_error",
            "status_code": status,
            "message": f"DeepSeek 余额查询失败（HTTP {status}）{hint}",
        }
    except httpx.HTTPError as exc:
        return {"error": "request_failed", "message": f"DeepSeek 余额查询请求失败：{exc}"}
    try:
        payload = response.json()
    except ValueError:
        return _invalid_response()
    return _parse_balance(payload)


@tool
def deepseek_balance() -> DeepseekBalanceResult | DeepseekBalanceError:
    """查询当前 DeepSeek 账户的可用余额（只读、实时）。

    当用户问“DeepSeek 余额多少 / 还剩多少钱 / 充值余额或赠送余额还有多少”等涉及
    DeepSeek 账户余额的问题时调用本工具，不要凭猜测回答。返回 is_available
    （账号当前是否可用）及各币种的 total_balance / granted_balance /
    topped_up_balance，并附查询时间 checked_at（东八区 ISO 时间）。
    本工具不返回 API Key，不会充值、消费或修改账户。
    """
    api_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        return {"error": "missing_api_key", "message": "DEEPSEEK_API_KEY 未配置，无法查询 DeepSeek 余额"}
    return _query_balance(api_key=api_key, base_url=os.environ.get("DEEPSEEK_BASE_URL"))
