from __future__ import annotations

import json
from pathlib import Path

from deskpet.sidecar.face_observe import (
    apply_presence_hold,
    load_config,
    pick_face,
    snapshot_from_response,
)


def _face(name: str, *, known: bool, distance: float = 0.3, w: int = 100, h: int = 120) -> dict:
    return {
        "name": name,
        "is_known": known,
        "distance": distance,
        "box": {"x": 0, "y": 0, "w": w, "h": h},
    }


def test_no_faces_means_absent() -> None:
    snapshot = snapshot_from_response({"faces": []}, {"张威": "me"}, 123)

    assert snapshot["present"] is False
    assert snapshot["identity"] is None
    assert snapshot["confidence"] == 0.0
    assert snapshot["faces"] == 0
    assert snapshot["ts_ms"] == 123


def test_known_face_is_mapped_to_identity_key() -> None:
    response = {"faces": [_face("张威", known=True, distance=0.2)]}

    snapshot = snapshot_from_response(response, {"张威": "me"}, 1)

    assert snapshot["present"] is True
    assert snapshot["identity"] == "me"
    assert snapshot["confidence"] == 0.8


def test_known_but_unmapped_face_falls_back_to_unknown() -> None:
    response = {"faces": [_face("李四", known=True)]}

    snapshot = snapshot_from_response(response, {"张威": "me"}, 1)

    assert snapshot["identity"] == "unknown"
    assert snapshot["confidence"] == 0.0


def test_unrecognized_face_counts_as_present() -> None:
    response = {"faces": [_face("陌生人", known=False, distance=0.95)]}

    snapshot = snapshot_from_response(response, {"张威": "me"}, 1)

    assert snapshot["present"] is True
    assert snapshot["identity"] == "unknown"


def test_tiny_face_still_counts_as_present() -> None:
    response = {"faces": [_face("人脸太小", known=False, w=10, h=10)]}

    snapshot = snapshot_from_response(response, {"张威": "me"}, 1)

    assert snapshot["present"] is True
    assert snapshot["faces"] == 1


def test_pick_face_prefers_largest_box() -> None:
    faces = [_face("甲", known=False, w=40, h=40), _face("乙", known=False, w=200, h=200)]

    assert pick_face(faces) is faces[1]


def test_confidence_is_clamped() -> None:
    response = {"faces": [_face("张威", known=True, distance=1.4)]}

    snapshot = snapshot_from_response(response, {"张威": "me"}, 1)

    assert snapshot["confidence"] == 0.0


def _absent(ts_ms: int) -> dict:
    return {"present": False, "identity": None, "confidence": 0.0, "faces": 0, "ts_ms": ts_ms}


def _present(ts_ms: int) -> dict:
    return {"present": True, "identity": "me", "confidence": 0.6, "faces": 1, "ts_ms": ts_ms}


def test_presence_hold_reuses_last_hit_within_window() -> None:
    held, last, last_ms = apply_presence_hold(_absent(1000), _present(500), 500, 3000)

    assert held["present"] is True
    assert held["identity"] == "me"
    assert held["ts_ms"] == 1000
    assert last == _present(500)
    assert last_ms == 500


def test_presence_hold_expires() -> None:
    held, last, _ = apply_presence_hold(_absent(4000), _present(500), 500, 3000)

    assert held["present"] is False
    assert last is None


def test_presence_hold_without_previous_hit_stays_absent() -> None:
    held, last, _ = apply_presence_hold(_absent(1000), None, 0, 3000)

    assert held["present"] is False
    assert last is None


def test_present_snapshot_refreshes_hold_anchor() -> None:
    held, last, last_ms = apply_presence_hold(_present(1200), _present(500), 500, 3000)

    assert held is last
    assert held["ts_ms"] == 1200
    assert last_ms == 1200


def test_load_config_applies_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "sidecar.json"
    config_path.write_text(json.dumps({"identity_map": {"张威": "me"}}), encoding="utf-8")

    cfg = load_config(config_path)

    assert cfg["camera_index"] == 0
    assert cfg["capture_width"] == 480
    assert cfg["interval_seconds"] == 1.5
    assert cfg["console_url"] == "http://127.0.0.1:7861"
    assert cfg["observe_port"] == 8124
    assert cfg["threshold"] == 0.68
    assert cfg["jpeg_quality"] == 85
    assert cfg["presence_hold_seconds"] == 3.0
    assert cfg["identity_map"] == {"张威": "me"}
