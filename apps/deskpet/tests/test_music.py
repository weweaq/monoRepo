from __future__ import annotations

from pathlib import Path

from deskpet.app import _apply_music
from deskpet.music import MusicPlayer
from deskpet.state import Decision


def test_disabled_player_is_noop(tmp_path: Path):
    player = MusicPlayer(enabled=False)
    assert player.play(tmp_path / "a.mp3") is False
    assert player.current is None
    player.stop()


def test_missing_file_is_skipped(tmp_path: Path):
    player = MusicPlayer(enabled=True)
    assert player.play(tmp_path / "nope.mp3") is False
    assert player.current is None


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def play(self, path: str) -> bool:
        self.calls.append(("play", path))
        return True

    def stop(self) -> None:
        self.calls.append(("stop",))


def test_music_decision_plays_or_stops():
    player = _Recorder()
    _apply_music(Decision(state="greeting", music="D:/music/me.mp3"), player, True)
    _apply_music(Decision(state="reacting", music=""), player, True)
    assert player.calls == [("play", "D:/music/me.mp3"), ("stop",)]


def test_no_music_signal_leaves_audio_unchanged():
    player = _Recorder()
    _apply_music(Decision(state="reacting"), player, True)
    assert player.calls == []


def test_sleep_stop_respects_stop_on_absent():
    decision = Decision(state="nobody", stop_music=True)
    player = _Recorder()
    _apply_music(decision, player, False)
    assert player.calls == []

    _apply_music(decision, player, True)
    assert player.calls == [("stop",)]
