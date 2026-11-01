"""无边框透明置顶窗：帧动画、拖拽、点击。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QWidget

from ..character import CharacterPack

_DRAG_THRESHOLD_PX = 4
_MIN_HOLD_MS = 600


class PetWindow(QWidget):
    clicked = Signal()
    drag_started = Signal()
    drag_ended = Signal()
    action_finished = Signal()

    def __init__(self, pack: CharacterPack) -> None:
        super().__init__()
        self._pack = pack
        self._frames: tuple[Path, ...] = ()
        self._index = 0
        self._press_global: QPoint | None = None
        self._dragging = False

        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(int(pack.width * pack.scale), int(pack.height * pack.scale))

        self._label = QLabel(self)
        self._label.setGeometry(0, 0, self.width(), self.height())
        self._label.setScaledContents(True)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance)

        self.play("default")

    def play(self, action_name: str) -> None:
        action = self._pack.action(action_name)
        animator = action.animator()
        self._frames = animator.sequence()
        self._index = 0
        self._render()
        # 单帧动作（angry/fall 等）按 refresh_ms 播完只有 100ms，肉眼看不出反应，
        # 因此给单帧动作一个最小停留时长。
        interval = max(animator.refresh_ms, _MIN_HOLD_MS) if len(self._frames) == 1 else animator.refresh_ms
        self._timer.start(interval)

    def _render(self) -> None:
        if not self._frames:
            return
        pixmap = QPixmap(str(self._frames[self._index]))
        if pixmap.isNull():
            self._label.setText("□")
            return
        self._label.setPixmap(pixmap)

    def _advance(self) -> None:
        if not self._frames:
            self._timer.stop()
            return
        self._index += 1
        if self._index >= len(self._frames):
            self._timer.stop()
            self.action_finished.emit()
            return
        self._render()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._dragging = False
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press_global is None or not (event.buttons() & Qt.LeftButton):
            return
        delta = event.globalPosition().toPoint() - self._press_global
        if not self._dragging and delta.manhattanLength() >= _DRAG_THRESHOLD_PX:
            self._dragging = True
            self.drag_started.emit()
        if self._dragging:
            self.move(self.pos() + delta)
            self._press_global = event.globalPosition().toPoint()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        was_dragging = self._dragging
        self._press_global = None
        self._dragging = False
        if was_dragging:
            self.drag_ended.emit()
        else:
            self.clicked.emit()
