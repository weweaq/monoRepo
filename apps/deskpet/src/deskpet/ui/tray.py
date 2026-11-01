"""系统托盘：暂停感知、退出。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..character import CharacterPack


def build_tray(
    pack: CharacterPack,
    on_toggle: Callable[[bool], None],
    on_quit: Callable[[], None],
) -> QSystemTrayIcon | None:
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    icon = QIcon(str(pack.action("default").frames[0]))
    tray = QSystemTrayIcon(icon)
    menu = QMenu()
    toggle = QAction("暂停感知", menu)
    toggle.setCheckable(True)
    toggle.triggered.connect(on_toggle)
    quit_action = QAction("退出", menu)
    quit_action.triggered.connect(on_quit)
    menu.addAction(toggle)
    menu.addSeparator()
    menu.addAction(quit_action)
    tray.setContextMenu(menu)
    tray.setToolTip("deskpet")
    tray.show()
    return tray
