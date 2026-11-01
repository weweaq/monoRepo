from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from deskpet.character import CharacterPackError, load_pack


def _write_pack(root: Path, *, frames: dict[str, int], act_conf: dict | None = None) -> Path:
    root.mkdir(parents=True)
    (root / "pet_conf.json").write_text(
        json.dumps(
            {
                "width": 98,
                "height": 98,
                "scale": 1.0,
                "default": "default",
                "drag": "drag",
                "fall": "fall",
                "on_floor": "onfloor",
                "random_act": [
                    {"name": "站立", "act_list": ["default"], "act_prob": 1.0, "act_type": [2, 0]},
                    {"name": "生气", "act_list": ["angry"], "act_prob": 0.5, "act_type": [0, 0]},
                ],
            }
        ),
        encoding="utf-8",
    )
    conf = act_conf or {
        "default": {"images": "stand", "act_num": 1},
        "drag": {"images": "drag", "act_num": 1},
        "fall": {"images": "fall", "act_num": 1},
        "onfloor": {"images": "angry", "act_num": 1, "frame_refresh": 0.1},
    }
    (root / "act_conf.json").write_text(json.dumps(conf), encoding="utf-8")
    action_dir = root / "action"
    action_dir.mkdir()
    for prefix, count in frames.items():
        for index in range(count):
            (action_dir / f"{prefix}_{index}.png").write_bytes(b"")
    return root


def test_frames_sorted_by_integer(tmp_path: Path):
    root = _write_pack(tmp_path / "pack", frames={"stand": 12})
    pack = load_pack(root)
    frames = pack.action("default").frames
    assert len(frames) == 12
    assert frames[9].name == "stand_9.png"
    assert frames[10].name == "stand_10.png"


def test_act_num_is_repeat_count(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 3},
        act_conf={"default": {"images": "stand", "act_num": 2, "frame_refresh": 0.1}},
    )
    pack = load_pack(root)
    seq = pack.action("default").animator().sequence()
    assert len(seq) == 6
    assert pack.action("default").animator().refresh_ms == 100


def test_missing_action_falls_back_to_default(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1},
        act_conf={
            "default": {"images": "stand", "act_num": 1},
            "angry": {"images": "nope", "act_num": 1},
        },
    )
    pack = load_pack(root)
    assert "angry" not in pack.actions
    assert pack.action("angry").name == "default"
    assert any("angry" in w for w in pack.warnings)


def test_missing_default_raises(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1},
        act_conf={"angry": {"images": "stand", "act_num": 1}},
    )
    with pytest.raises(CharacterPackError):
        load_pack(root)


def test_missing_pet_conf_raises(tmp_path: Path):
    root = tmp_path / "empty"
    root.mkdir()
    with pytest.raises(CharacterPackError):
        load_pack(root)


def test_random_action_uses_configured_groups(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1, "angry": 1},
        act_conf={
            "default": {"images": "stand", "act_num": 1},
            "angry": {"images": "angry", "act_num": 1},
        },
    )
    pack = load_pack(root)
    rng = random.Random(0)
    picks = {pack.random_action(rng) for _ in range(50)}
    assert picks <= {"default", "angry"}
    assert "default" in picks
