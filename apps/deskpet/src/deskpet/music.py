"""按身份播放背景音乐（Windows MCI，零额外依赖）。

MCI 是 Windows 自带的多媒体控制接口，支持 mp3/wav 等常见格式；
非 Windows 平台或关闭音乐时全部退化为 no-op，不影响桌宠主流程。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ALIAS = "deskpet_bgm"
_MCI_TYPES = {".wav": "waveaudio"}


def _mci_type(path: Path) -> str:
    return _MCI_TYPES.get(path.suffix.lower(), "mpegvideo")


class MusicPlayer:
    def __init__(self, enabled: bool = True, volume: int = 60, alias: str = _ALIAS) -> None:
        self._enabled = bool(enabled) and sys.platform == "win32"
        self._volume = max(0, min(100, int(volume)))
        self._alias = alias
        self._current: Path | None = None
        self._opened = False
        self._winmm: Any = None
        self._warned_unavailable = False

    @property
    def current(self) -> Path | None:
        return self._current

    def play(self, path: str | Path) -> bool:
        """播放指定音频；同一首正在播放时不重启。失败只告警，不抛异常。"""
        if not self._enabled:
            return False
        target = Path(path).expanduser()
        if not target.is_file():
            logger.warning("music: 音频文件不存在，跳过播放: %s", target)
            return False
        if self._current == target and self._opened:
            return True
        self.stop()
        code, message = self._send(f'open "{target}" type {_mci_type(target)} alias {self._alias}')
        if code:
            logger.warning("music: 打开音频失败(%s): %s", code, message)
            return False
        self._opened = True
        self._send(f"setaudio {self._alias} volume to {self._volume * 10}")
        code, message = self._send(f"play {self._alias} from 0")
        if code:
            logger.warning("music: 播放音频失败(%s): %s", code, message)
            self.stop()
            return False
        self._current = target
        return True

    def stop(self) -> None:
        if self._opened:
            self._send(f"stop {self._alias}")
            self._send(f"close {self._alias}")
        self._opened = False
        self._current = None

    def close(self) -> None:
        self.stop()

    def _send(self, command: str) -> tuple[int, str]:
        winmm = self._load_winmm()
        if winmm is None:
            return 1, "winmm 不可用"
        import ctypes

        code = int(winmm.mciSendStringW(command, None, 0, None))
        if not code:
            return 0, ""
        buffer = ctypes.create_unicode_buffer(256)
        winmm.mciGetErrorStringW(code, buffer, 256)
        return code, buffer.value

    def _load_winmm(self) -> Any:
        if self._winmm is not None:
            return self._winmm
        if sys.platform != "win32":
            if not self._warned_unavailable:
                logger.warning("music: 当前平台不支持 MCI 播放，音乐功能已禁用")
                self._warned_unavailable = True
            return None
        import ctypes
        from ctypes import wintypes

        winmm = ctypes.WinDLL("winmm")
        winmm.mciSendStringW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.UINT, wintypes.HWND]
        winmm.mciSendStringW.restype = wintypes.DWORD
        winmm.mciGetErrorStringW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.UINT]
        winmm.mciGetErrorStringW.restype = wintypes.BOOL
        self._winmm = winmm
        return winmm
