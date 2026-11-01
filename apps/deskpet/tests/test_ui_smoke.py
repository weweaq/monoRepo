from __future__ import annotations

import json
from pathlib import Path

from deskpet.character import load_pack


def _pack(tmp_path: Path) -> Path:
    root = tmp_path / "pack"
    root.mkdir()
    (root / "pet_conf.json").write_text(
        json.dumps({"width": 98, "height": 98, "scale": 1.0, "random_act": []}), encoding="utf-8"
    )
    (root / "act_conf.json").write_text(
        json.dumps({"default": {"images": "stand", "act_num": 1}, "angry": {"images": "angry", "act_num": 1}}),
        encoding="utf-8",
    )
    action_dir = root / "action"
    action_dir.mkdir()
    (action_dir / "stand_0.png").write_bytes(b"")
    (action_dir / "stand_1.png").write_bytes(b"")
    (action_dir / "angry_0.png").write_bytes(b"")
    return root


def test_window_constructs_and_plays(qapp, tmp_path: Path):
    from deskpet.ui.pet_window import PetWindow

    window = PetWindow(load_pack(_pack(tmp_path)))
    window.play("default")
    assert window.width() == 98
    assert window.height() == 98
    window.close()


def test_single_frame_action_holds_visible_time(qapp, tmp_path: Path):
    from deskpet.ui.pet_window import PetWindow

    window = PetWindow(load_pack(_pack(tmp_path)))
    window.play("angry")
    assert window._timer.interval() >= 600
    window.play("default")
    assert window._timer.interval() < 600
    window.close()
