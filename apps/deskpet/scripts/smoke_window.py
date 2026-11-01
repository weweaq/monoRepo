"""手动冒烟：3 秒透明置顶窗，验证 Qt 平台插件与透明属性。"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget


class _Smoke(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(120, 120)
        self.move(200, 200)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setBrush(QColor(255, 120, 160, 200))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(10, 10, 100, 100)


def main() -> int:
    app = QApplication(sys.argv)
    window = _Smoke()
    window.show()
    QTimer.singleShot(3000, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
