from __future__ import annotations

import io
import json

from deskpet.adapters.http_perception import HttpPerception
from deskpet.adapters.null_perception import NullPerception


class _FakeResponse(io.BytesIO):
    def __init__(self, payload: dict | None, status: int = 200):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch(monkeypatch, handler):
    monkeypatch.setattr("urllib.request.urlopen", handler)


def test_null_perception_always_present():
    ev = NullPerception().poll()
    assert ev.present is True
    assert ev.identity == "unknown"


def test_http_requires_stable_polls(monkeypatch):
    payload = {"present": True, "identity": "me", "confidence": 0.9, "ts_ms": 1}
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(payload))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=2)
    assert source.poll() is None
    ev = source.poll()
    assert ev.identity == "me"
    assert ev.faces == 1


def test_http_identity_flip_resets_stability(monkeypatch):
    payloads = iter(
        [
            {"present": True, "identity": "me"},
            {"present": True, "identity": "guest"},
            {"present": True, "identity": "guest"},
        ]
    )
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(next(payloads)))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=2)
    assert source.poll() is None
    assert source.poll() is None
    assert source.poll().identity == "guest"


def test_http_errors_return_none(monkeypatch):
    def boom(*args, **kwargs):
        raise TimeoutError("sidecar down")

    _patch(monkeypatch, boom)
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    assert source.poll() is None

    _patch(monkeypatch, lambda *a, **k: _FakeResponse(None, status=500))
    assert source.poll() is None

    _patch(monkeypatch, lambda *a, **k: _FakeResponse({"present": "bad"}))
    source2 = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    assert source2.poll().present is True


def test_absent_payload_normalizes_identity(monkeypatch):
    payload = {"present": False, "identity": "me", "confidence": 0.0}
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(payload))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    ev = source.poll()
    assert ev.present is False
    assert ev.identity is None
