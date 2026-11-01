"""DyberPet 角色资源加载器（纯标准库，不依赖 Qt）。

格式实测口径（见 spec §9）：
- act_num 是动作播放次数，不是帧数；
- 帧按文件名数字后缀整数序加载，_10 必须排在 _9 之后；
- frame_refresh 缺省 0.2 秒。
"""

from __future__ import annotations

import json
import logging
import random
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_FRAME_REFRESH = 0.2


class CharacterPackError(Exception):
    """角色包缺失或格式不可用。"""


@dataclass(frozen=True)
class Animator:
    frames: tuple[Path, ...]
    refresh_ms: int
    repeat: int

    def sequence(self) -> tuple[Path, ...]:
        return self.frames * max(1, self.repeat)


@dataclass(frozen=True)
class Action:
    name: str
    frames: tuple[Path, ...]
    refresh_ms: int
    repeat: int
    need_move: bool
    direction: str | None

    def animator(self) -> Animator:
        return Animator(self.frames, self.refresh_ms, self.repeat)


@dataclass(frozen=True)
class RandomAct:
    name: str
    acts: tuple[str, ...]
    prob: float


@dataclass(frozen=True)
class CharacterPack:
    root: Path
    width: int
    height: int
    scale: float
    actions: dict[str, Action]
    random_acts: tuple[RandomAct, ...]
    warnings: tuple[str, ...] = ()

    def action(self, name: str | None) -> Action:
        if name and name in self.actions:
            return self.actions[name]
        if "default" in self.actions:
            return self.actions["default"]
        raise CharacterPackError(f"角色包缺少 default 动作: {self.root}")

    def random_action(self, rng: random.Random) -> str:
        groups = [a for a in self.random_acts if a.acts and a.prob > 0]
        if not groups:
            return "default"
        pick = rng.random() * sum(a.prob for a in groups)
        acc = 0.0
        for group in groups:
            acc += group.prob
            if pick <= acc:
                return rng.choice(group.acts)
        return rng.choice(groups[-1].acts)


def _load_json(path: Path) -> dict:
    if not path.is_file():
        raise CharacterPackError(f"缺少配置文件: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _frame_paths(action_dir: Path, prefix: str) -> tuple[Path, ...]:
    found: list[tuple[int, Path]] = []
    for path in action_dir.glob(f"{prefix}_*.png"):
        suffix = path.stem[len(prefix) + 1 :]
        if suffix.isdigit():
            found.append((int(suffix), path))
    found.sort(key=lambda item: item[0])
    return tuple(path for _, path in found)


def load_pack(root: str | Path) -> CharacterPack:
    root = Path(root)
    pet_conf = _load_json(root / "pet_conf.json")
    act_conf = _load_json(root / "act_conf.json")
    action_dir = root / "action"

    actions: dict[str, Action] = {}
    warnings: list[str] = []
    for name, spec in act_conf.items():
        prefix = str(spec.get("images") or name)
        frames = _frame_paths(action_dir, prefix)
        if not frames:
            warnings.append(f"动作 {name} 无帧文件（前缀 {prefix}），已跳过")
            continue
        refresh = float(spec.get("frame_refresh") or _DEFAULT_FRAME_REFRESH)
        actions[name] = Action(
            name=name,
            frames=frames,
            refresh_ms=max(1, int(refresh * 1000)),
            repeat=int(spec.get("act_num") or 1),
            need_move=bool(spec.get("need_move") or False),
            direction=spec.get("direction"),
        )

    if "default" not in actions:
        raise CharacterPackError(f"角色包缺少 default 动作的帧: {action_dir}")

    width = int(pet_conf.get("width") or 0)
    height = int(pet_conf.get("height") or 0)
    if width <= 0 or height <= 0:
        raise CharacterPackError(f"pet_conf.json 的 width/height 非法: {width}x{height}")

    random_acts = tuple(
        RandomAct(
            name=str(item.get("name") or ""),
            acts=tuple(str(act) for act in item.get("act_list") or ()),
            prob=float(item.get("act_prob") or 0.0),
        )
        for item in pet_conf.get("random_act") or ()
    )

    for warning in warnings:
        logger.warning("deskpet.character: %s", warning)

    return CharacterPack(
        root=root,
        width=width,
        height=height,
        scale=float(pet_conf.get("scale") or 1.0),
        actions=actions,
        random_acts=random_acts,
        warnings=tuple(warnings),
    )
