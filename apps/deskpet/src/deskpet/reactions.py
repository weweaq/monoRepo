"""身份 → 动作/台词；气泡冷却与每小时上限。"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

_HOUR_MS = 3_600_000
_GENERIC_LINES = ("……",)


@dataclass(frozen=True)
class IdentityReaction:
    key: str
    display_name: str
    greet_action: str = "default"
    switch_action: str = "default"
    click_action: str = "default"
    greet_lines: tuple[str, ...] = ()
    switch_lines: tuple[str, ...] = ()
    click_lines: tuple[str, ...] = ()
    music: str = ""


@dataclass(frozen=True)
class BubblePolicy:
    cooldown_ms: int = 120_000
    max_per_hour: int = 8


class ReactionBook:
    def __init__(
        self,
        identities: dict[str, IdentityReaction],
        fallback_key: str = "unknown",
        policy: BubblePolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._identities = dict(identities)
        self._fallback_key = fallback_key
        self._policy = policy or BubblePolicy()
        self._rng = rng or random.Random()
        self._last_bubble_ms: int | None = None
        self._hour_stamps: list[int] = []

    def resolve(self, identity: str | None) -> IdentityReaction:
        key = identity if identity in self._identities else self._fallback_key
        if key in self._identities:
            return self._identities[key]
        return IdentityReaction(key=str(identity or "unknown"), display_name="?", greet_lines=_GENERIC_LINES)

    def take_line(self, identity: str | None, reason: str, now_ms: int) -> str | None:
        if self._last_bubble_ms is not None and now_ms - self._last_bubble_ms < self._policy.cooldown_ms:
            return None
        self._hour_stamps = [t for t in self._hour_stamps if now_ms - t < _HOUR_MS]
        if len(self._hour_stamps) >= self._policy.max_per_hour:
            return None
        reaction = self.resolve(identity)
        pool = {
            "greet": reaction.greet_lines,
            "switch": reaction.switch_lines or reaction.greet_lines,
            "click": reaction.click_lines,
        }.get(reason, reaction.greet_lines)
        if not pool:
            return None
        line = self._rng.choice(pool)
        self._last_bubble_ms = now_ms
        self._hour_stamps.append(now_ms)
        return line


def _resolve_music(value: object, base_dir: Path) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return str(path)


def _parse_reaction(key: str, raw: dict, base_dir: Path) -> IdentityReaction:
    return IdentityReaction(
        key=key,
        display_name=str(raw.get("display_name") or key),
        greet_action=str(raw.get("greet_action") or "default"),
        switch_action=str(raw.get("switch_action") or "default"),
        click_action=str(raw.get("click_action") or "default"),
        greet_lines=tuple(str(x) for x in raw.get("greet_lines") or ()),
        switch_lines=tuple(str(x) for x in raw.get("switch_lines") or ()),
        click_lines=tuple(str(x) for x in raw.get("click_lines") or ()),
        music=_resolve_music(raw.get("music"), base_dir),
    )


def load_reactions(
    path: str | Path,
    policy: BubblePolicy | None = None,
    rng: random.Random | None = None,
) -> ReactionBook:
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    identities = {
        key: _parse_reaction(key, value, path.parent) for key, value in (raw.get("identities") or {}).items()
    }
    return ReactionBook(
        identities=identities,
        fallback_key=str(raw.get("fallback_identity") or "unknown"),
        policy=policy,
        rng=rng,
    )
