from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from deskpet.ports import PresenceEvent


def test_presence_event_defaults():
    ev = PresenceEvent(present=True, identity="me", confidence=0.9, ts_ms=1)
    assert ev.faces == 1


def test_presence_event_is_frozen():
    ev = PresenceEvent(present=False, identity=None, confidence=0.0, ts_ms=1)
    assert ev.present is False
    assert ev.identity is None
    with pytest.raises(FrozenInstanceError):
        ev.faces = 2
