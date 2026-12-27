"""配置加载与运行组装。"""

from __future__ import annotations

import json
import logging
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .adapters.http_perception import HttpPerception
from .adapters.null_context import NullContext
from .adapters.null_perception import NullPerception
from .character import load_pack
from .music import MusicPlayer
from .reactions import BubblePolicy, load_reactions
from .state import Decision, StateConfig, StateMachine
from .ui.bubble import Bubble
from .ui.pet_window import PetWindow
from .ui.tray import build_tray

logger = logging.getLogger(__name__)

_IDLE_MIN_MS = 5_000
_IDLE_MAX_MS = 15_000


class AppConfigError(Exception):
    """配置缺失或非法。"""


@dataclass(frozen=True)
class AppConfig:
    pack_dir: Path
    scale: float
    anchor: str
    margin: tuple[int, int]
    always_on_top: bool
    perception_kind: str
    endpoint: str
    poll_seconds: float
    absent_after_ms: int
    stable_polls: int
    timeout_seconds: float
    bubble_duration_ms: int
    bubble_cooldown_ms: int
    bubble_max_per_hour: int
    reactions_path: Path
    music_enabled: bool
    music_volume: int
    music_stop_on_absent: bool


def load_config(path: str | Path) -> AppConfig:
    path = Path(path)
    if not path.is_file():
        raise AppConfigError(f"缺少配置文件: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))

    perception = raw.get("perception") or {}
    kind = str(perception.get("kind") or "null")
    if kind not in ("null", "http"):
        raise AppConfigError(f"perception.kind 非法: {kind}")

    character = raw.get("character") or {}
    window = raw.get("window") or {}
    bubble = raw.get("bubble") or {}
    music = raw.get("music") or {}
    margin = window.get("margin") or (48, 48)

    return AppConfig(
        pack_dir=Path(character.get("pack_dir") or ""),
        scale=float(character.get("scale") or 1.0),
        anchor=str(window.get("anchor") or "bottom_right"),
        margin=(int(margin[0]), int(margin[1])),
        always_on_top=bool(window.get("always_on_top", True)),
        perception_kind=kind,
        endpoint=str(perception.get("endpoint") or "http://127.0.0.1:8124/observe"),
        poll_seconds=float(perception.get("poll_seconds") or 5),
        absent_after_ms=int(float(perception.get("absent_after_seconds") or 60) * 1000),
        stable_polls=int(perception.get("stable_polls") or 2),
        timeout_seconds=float(perception.get("timeout_seconds") or 2),
        bubble_duration_ms=int(float(bubble.get("duration_seconds") or 6) * 1000),
        bubble_cooldown_ms=int(float(bubble.get("cooldown_seconds") or 120) * 1000),
        bubble_max_per_hour=int(bubble.get("max_per_hour") or 8),
        reactions_path=path.parent / str(raw.get("reactions") or "reactions.json"),
        music_enabled=bool(music.get("enabled", True)),
        music_volume=int(music.get("volume", 60)),
        music_stop_on_absent=bool(music.get("stop_on_absent", True)),
    )


def _window_rect_left(window: PetWindow) -> int | None:
    """读取窗口物理左上角 x（仅 Windows）。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(int(window.winId()), ctypes.byref(rect))
        return int(rect.left)
    except Exception:
        return None


def _placement_scale(window: PetWindow) -> float:
    """Qt 逻辑坐标 → 物理像素的倍率。

    Windows 高 DPI 下 move() 传入的逻辑坐标会被系统按缩放比放大，
    而 QScreen.geometry() 在部分环境返回的是物理尺寸；用 1 像素探针
    实测倍率，避免右下角定位被推到屏幕外。
    """
    window.move(100, 100)
    left = _window_rect_left(window)
    if left is None or left <= 0:
        return 1.0
    ratio = left / 100.0
    return ratio if ratio > 0 else 1.0


def _place_window(window: PetWindow, cfg: AppConfig) -> None:
    screen = QApplication.primaryScreen().availableGeometry()
    scale = _placement_scale(window)
    logical_w = screen.width() / scale
    logical_h = screen.height() / scale
    margin_x, margin_y = cfg.margin
    window.move(
        int(logical_w) - window.width() - margin_x,
        int(logical_h) - window.height() - margin_y,
    )


def _apply_music(decision: Decision, player: MusicPlayer, stop_on_absent: bool) -> None:
    """按 Decision 驱动音乐：None 不改，空串停曲，非空切曲；离场停曲另受配置控制。"""
    if decision.music is not None:
        if decision.music:
            player.play(decision.music)
        else:
            player.stop()
    if decision.stop_music and stop_on_absent:
        player.stop()


def run(config_path: str | Path) -> int:
    cfg = load_config(config_path)
    pack = load_pack(cfg.pack_dir)
    book = load_reactions(
        cfg.reactions_path,
        policy=BubblePolicy(cooldown_ms=cfg.bubble_cooldown_ms, max_per_hour=cfg.bubble_max_per_hour),
    )
    machine = StateMachine(book, StateConfig(absent_after_ms=cfg.absent_after_ms))
    perception = (
        HttpPerception(cfg.endpoint, cfg.timeout_seconds, cfg.stable_polls)
        if cfg.perception_kind == "http"
        else NullPerception()
    )
    _context = NullContext()
    logger.info("deskpet: context snapshot keys=%s", sorted(_context.snapshot()))
    music_player = MusicPlayer(cfg.music_enabled, cfg.music_volume)
    rng = random.Random()

    app = QApplication.instance() or QApplication([sys.argv[0]])
    window = PetWindow(pack)
    bubble = Bubble()
    window.setWindowTitle("deskpet")
    _place_window(window, cfg)
    window.show()

    paused = {"value": False}

    def apply(decision: Decision | None) -> None:
        if decision is None:
            return
        if decision.bubble:
            bubble.show_text(
                decision.bubble,
                window.x() + window.width() // 2,
                window.y(),
                cfg.bubble_duration_ms,
            )
            machine.on_bubble_shown()
        _apply_music(decision, music_player, cfg.music_stop_on_absent)
        if decision.action:
            window.play(decision.action)

    def idle_action() -> None:
        if machine.state == "idle" and not paused["value"]:
            window.play(pack.random_action(rng))
        QTimer.singleShot(rng.randint(_IDLE_MIN_MS, _IDLE_MAX_MS), idle_action)

    def poll() -> None:
        if paused["value"]:
            return
        apply(machine.handle_presence(perception.poll(), _now_ms()))

    def on_action_finished() -> None:
        apply(machine.handle_action_finished())

    def on_click() -> None:
        apply(machine.handle_click(_now_ms()))

    def on_drag_start() -> None:
        apply(machine.handle_drag_start())

    def on_drag_end() -> None:
        apply(machine.handle_drag_end())

    def on_bubble_closed() -> None:
        apply(machine.on_bubble_closed())

    def toggle_paused(checked: bool) -> None:
        paused["value"] = checked

    window.clicked.connect(on_click)
    window.drag_started.connect(on_drag_start)
    window.drag_ended.connect(on_drag_end)
    window.action_finished.connect(on_action_finished)
    bubble.closed.connect(on_bubble_closed)
    app.aboutToQuit.connect(music_player.close)

    tray = build_tray(pack, toggle_paused, app.quit)
    if tray is None:
        logger.warning("deskpet: 系统托盘不可用，右键菜单仍可退出")

    poll_timer = QTimer()
    poll_timer.timeout.connect(poll)
    poll_timer.start(max(1, int(cfg.poll_seconds * 1000)))
    QTimer.singleShot(rng.randint(_IDLE_MIN_MS, _IDLE_MAX_MS), idle_action)

    return app.exec()


def _now_ms() -> int:
    return int(time.time() * 1000)
