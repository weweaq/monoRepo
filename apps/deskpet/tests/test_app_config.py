from __future__ import annotations

import json
from pathlib import Path

import pytest

from deskpet.app import AppConfigError, load_config


def _write(path: Path, overrides: dict | None = None) -> Path:
    raw = {
        "character": {"pack_dir": "pack", "scale": 1.0},
        "window": {"anchor": "bottom_right", "margin": [48, 48], "always_on_top": True},
        "perception": {
            "kind": "null",
            "endpoint": "http://127.0.0.1:8124/observe",
            "poll_seconds": 5,
            "absent_after_seconds": 60,
            "stable_polls": 2,
            "timeout_seconds": 2,
        },
        "bubble": {"duration_seconds": 6, "cooldown_seconds": 120, "max_per_hour": 8},
        "reactions": "reactions.json",
    }
    if overrides:
        for key, value in overrides.items():
            raw[key] = value
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def test_load_config_maps_units(tmp_path: Path):
    path = _write(tmp_path / "deskpet.json")
    cfg = load_config(path)
    assert cfg.perception_kind == "null"
    assert cfg.absent_after_ms == 60_000
    assert cfg.bubble_duration_ms == 6_000
    assert cfg.bubble_cooldown_ms == 120_000
    assert cfg.reactions_path == tmp_path / "reactions.json"
    assert cfg.music_enabled is True
    assert cfg.music_volume == 60
    assert cfg.music_stop_on_absent is True


def test_music_block_overrides_defaults(tmp_path: Path):
    path = _write(
        tmp_path / "deskpet.json",
        {"music": {"enabled": False, "volume": 30, "stop_on_absent": False}},
    )
    cfg = load_config(path)
    assert cfg.music_enabled is False
    assert cfg.music_volume == 30
    assert cfg.music_stop_on_absent is False


def test_unknown_perception_kind_rejected(tmp_path: Path):
    path = _write(
        tmp_path / "deskpet.json",
        {"perception": {"kind": "magic", "endpoint": "http://x", "poll_seconds": 5}},
    )
    with pytest.raises(AppConfigError):
        load_config(path)


def test_missing_config_raises(tmp_path: Path):
    with pytest.raises(AppConfigError):
        load_config(tmp_path / "nope.json")
