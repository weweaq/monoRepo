"""桌宠状态机（纯逻辑，不依赖 Qt）。

气泡优先级在状态层实现：气泡显示期间不接受点击台词，
只有身份切换可以抢占，因此无需额外队列。
"""

from __future__ import annotations

from dataclasses import dataclass

from .ports import PresenceEvent
from .reactions import ReactionBook

SLEEP_ACTION = "sleep"


@dataclass(frozen=True)
class StateConfig:
    absent_after_ms: int = 60_000


@dataclass(frozen=True)
class Decision:
    """一次状态转移的输出。

    ``music``：``None`` 表示不改音频；空串表示停止当前音乐；非空表示播放该路径。
    ``stop_music``：进入 ``nobody`` 时为真，是否真的停止由配置 ``music.stop_on_absent`` 决定。
    """

    state: str
    action: str | None = None
    bubble: str | None = None
    music: str | None = None
    stop_music: bool = False


class StateMachine:
    def __init__(self, reactions: ReactionBook, cfg: StateConfig | None = None) -> None:
        self._reactions = reactions
        self._cfg = cfg or StateConfig()
        self.state = "idle"
        self.identity: str | None = None
        self._absent_since_ms: int | None = None
        self._bubble_open = False

    def handle_presence(self, event: PresenceEvent | None, now_ms: int) -> Decision | None:
        if event is None:
            return None
        if not event.present:
            return self._handle_absent(now_ms)
        self._absent_since_ms = None
        if self.state == "nobody":
            self.identity = event.identity
            self.state = "greeting"
            reaction = self._reactions.resolve(event.identity)
            bubble = self._reactions.take_line(event.identity, "greet", now_ms)
            return Decision("greeting", reaction.greet_action, bubble, reaction.music)
        if event.identity != self.identity:
            self.identity = event.identity
            self.state = "reacting"
            reaction = self._reactions.resolve(event.identity)
            return Decision(
                "reacting",
                reaction.switch_action,
                self._reactions.take_line(event.identity, "switch", now_ms),
                reaction.music,
            )
        return None

    def _handle_absent(self, now_ms: int) -> Decision | None:
        if self._absent_since_ms is None:
            self._absent_since_ms = now_ms
        if self.state == "nobody":
            return None
        if now_ms - self._absent_since_ms < self._cfg.absent_after_ms:
            return None
        self.state = "nobody"
        self.identity = None
        self._bubble_open = False
        return Decision("nobody", SLEEP_ACTION, stop_music=True)

    def handle_click(self, now_ms: int) -> Decision | None:
        if self.state in ("dragging", "nobody"):
            return None
        reaction = self._reactions.resolve(self.identity)
        bubble = None if self._bubble_open else self._reactions.take_line(self.identity, "click", now_ms)
        self.state = "reacting"
        return Decision("reacting", reaction.click_action, bubble)

    def handle_drag_start(self) -> Decision | None:
        if self.state == "dragging":
            return None
        self.state = "dragging"
        return Decision("dragging", "drag")

    def handle_drag_end(self) -> Decision | None:
        if self.state != "dragging":
            return None
        self.state = "fallen"
        return Decision("fallen", "fall")

    def handle_action_finished(self) -> Decision | None:
        if self.state in ("dragging", "nobody"):
            return None
        if self._bubble_open:
            self.state = "talking"
            return Decision("talking")
        self.state = "idle"
        return Decision("idle", "default")

    def on_bubble_shown(self) -> None:
        self._bubble_open = True

    def on_bubble_closed(self) -> Decision:
        self._bubble_open = False
        self.state = "idle"
        return Decision("idle", "default")
