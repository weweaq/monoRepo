"""说话气泡：无边框透明、自动消失、位于宠物上方。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QLabel, QWidget

_MAX_WIDTH_PX = 260
_PADDING_PX = 10


class Bubble(QWidget):
    closed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._label = QLabel(self)
        self._label.setWordWrap(True)
        self._label.setStyleSheet("color: #2b2b2b; background: transparent; font-size: 13px;")
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._hide_and_notify)

    def text(self) -> str:
        return self._label.text()

    def show_text(self, text: str, anchor_x: int, anchor_y: int, duration_ms: int) -> None:
        self._label.setText(text)
        self._label.setFixedWidth(_MAX_WIDTH_PX - 2 * _PADDING_PX)
        self.adjustSize()
        x = anchor_x - self.width() // 2
        y = anchor_y - self.height() - 8
        self.move(max(0, x), max(0, y))
        self.show()
        self._timer.start(duration_ms)

    def _hide_and_notify(self) -> None:
        self.hide()
        self.closed.emit()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, self.width() - 1, self.height() - 1, 10, 10)
        painter.fillPath(path, QColor(255, 255, 255, 235))
        painter.setPen(QColor(200, 200, 200))
        painter.drawPath(path)

    def resizeEvent(self, event) -> None:
        self._label.setGeometry(
            _PADDING_PX, _PADDING_PX, self.width() - 2 * _PADDING_PX, self.height() - 2 * _PADDING_PX
        )
