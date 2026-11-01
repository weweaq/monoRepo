# deskpet 桌宠 MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 mono 新增 `apps/deskpet`，交付一个能读取 DyberPet 角色资源、置顶透明、可拖拽、按身份反应、会说话的 Windows 桌面宠物 MVP。

**Architecture:** 纯逻辑内核（`character` / `reactions` / `state`）+ 端口适配器（`ports` / `adapters`）+ Qt 渲染层（`ui`）。感知通过 sidecar 的 loopback HTTP 契约注入，MVP 默认 `null` 感知；内核不依赖 Qt，全部可单测。

**Tech Stack:** Python 3.13、PySide6>=6.8、uv workspace、pytest、ruff

**Spec:** `docs/superpowers/specs/2026-11-01-deskpet-design.md`

---

## 文件结构

| 文件 | 职责 |
|---|---|
| `apps/deskpet/pyproject.toml` | 成员声明、PySide6 依赖、入口 `deskpet` |
| `apps/deskpet/src/deskpet/ports.py` | `PresenceEvent` 与三个端口协议 |
| `apps/deskpet/src/deskpet/character.py` | DyberPet 资源加载 + 帧序列 |
| `apps/deskpet/src/deskpet/reactions.py` | 身份 → 动作/台词、气泡冷却与限流 |
| `apps/deskpet/src/deskpet/state.py` | 状态机（纯逻辑） |
| `apps/deskpet/src/deskpet/adapters/*.py` | 感知与上下文适配器 |
| `apps/deskpet/src/deskpet/ui/*.py` | 窗口、气泡、托盘 |
| `apps/deskpet/src/deskpet/app.py` | 配置加载与组装 |
| `apps/deskpet/src/deskpet/__main__.py` | CLI 入口 |
| `apps/deskpet/config/*.example.json` | 配置样例 |
| `apps/deskpet/tests/*.py` | 封闭测试 |

---

### Task 0: 工程骨架与 PySide6 可行性验证

**Files:**
- Create: `apps/deskpet/pyproject.toml`
- Create: `apps/deskpet/src/deskpet/__init__.py`
- Create: `apps/deskpet/scripts/smoke_window.py`

- [ ] **Step 1: 写 pyproject**

```toml
[project]
name = "deskpet"
version = "0.1.0"
description = "Windows 桌面宠物（DyberPet 资源格式，Companion 身体层）"
requires-python = ">=3.12"
dependencies = ["PySide6>=6.8"]

[project.scripts]
deskpet = "deskpet.__main__:main"

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools]
package-dir = { "" = "src" }
packages = ["deskpet", "deskpet.adapters", "deskpet.ui"]
```

- [ ] **Step 2: 写包初始化**

`apps/deskpet/src/deskpet/__init__.py`：

```python
"""deskpet：Windows 桌面宠物（Companion 身体层）。"""
```

- [ ] **Step 3: 同步并验证依赖可安装**

Run:

```powershell
uv sync --all-packages
uv run --package deskpet python -c "import PySide6; print(PySide6.__version__)"
```

Expected: 打印 `6.8.x` 或更高，无安装错误。若安装失败或版本 < 6.8，停止本计划并回报（不得静默降级）。

- [ ] **Step 4: 写透明置顶窗冒烟脚本**

`apps/deskpet/scripts/smoke_window.py`：

```python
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

    def paintEvent(self, event) -> None:  # noqa: N802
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
```

- [ ] **Step 5: 运行冒烟脚本**

Run:

```powershell
uv run --package deskpet python apps/deskpet/scripts/smoke_window.py
```

Expected: 屏幕出现一个半透明粉色圆形，3 秒后自动退出，退出码 0。

- [ ] **Step 6: 提交**

```powershell
git add apps/deskpet/pyproject.toml apps/deskpet/src/deskpet/__init__.py apps/deskpet/scripts/smoke_window.py uv.lock
git commit -m "feat(deskpet): scaffold app and verify PySide6 transparency"
```

---

### Task 1: 端口契约

**Files:**
- Create: `apps/deskpet/src/deskpet/ports.py`
- Test: `apps/deskpet/tests/test_ports.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_ports.py`：

```python
from __future__ import annotations

from deskpet.ports import PresenceEvent


def test_presence_event_defaults():
    ev = PresenceEvent(present=True, identity="me", confidence=0.9, ts_ms=1)
    assert ev.faces == 1


def test_presence_event_is_frozen():
    ev = PresenceEvent(present=False, identity=None, confidence=0.0, ts_ms=1)
    assert ev.present is False
    assert ev.identity is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ports.py -q`

Expected: FAIL，`ModuleNotFoundError: No module named 'deskpet.ports'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/ports.py`：

```python
"""感知、上下文与表达端口。UI 与状态机只通过这些协议交互。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class PresenceEvent:
    present: bool
    identity: str | None
    confidence: float
    ts_ms: int
    faces: int = 1


class PerceptionSource(Protocol):
    def poll(self) -> PresenceEvent | None:
        """返回 None 表示本次无有效信息（sidecar 超时/未启动）。"""
        ...


class ContextProvider(Protocol):
    def snapshot(self) -> dict[str, Any]:
        """预留：Companion 投影、langTrack 摘要、其它软件状态。"""
        ...


class SpeechSource(Protocol):
    def line_for(self, identity: str, reason: str) -> str | None:
        """预留：MVP 用模板实现，V2 换 LLM 实现。"""
        ...
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ports.py -q`

Expected: `2 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/ports.py apps/deskpet/tests/test_ports.py
git commit -m "feat(deskpet): add perception and speech port contracts"
```

---

### Task 2: DyberPet 角色资源加载器

**Files:**
- Create: `apps/deskpet/src/deskpet/character.py`
- Test: `apps/deskpet/tests/test_character_pack.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_character_pack.py`：

```python
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from deskpet.character import CharacterPackError, load_pack


def _write_pack(root: Path, *, frames: dict[str, int], act_conf: dict | None = None) -> Path:
    root.mkdir(parents=True)
    (root / "pet_conf.json").write_text(
        json.dumps(
            {
                "width": 98,
                "height": 98,
                "scale": 1.0,
                "default": "default",
                "drag": "drag",
                "fall": "fall",
                "on_floor": "onfloor",
                "random_act": [
                    {"name": "站立", "act_list": ["default"], "act_prob": 1.0, "act_type": [2, 0]},
                    {"name": "生气", "act_list": ["angry"], "act_prob": 0.5, "act_type": [0, 0]},
                ],
            }
        ),
        encoding="utf-8",
    )
    conf = act_conf or {
        "default": {"images": "stand", "act_num": 1},
        "drag": {"images": "drag", "act_num": 1},
        "fall": {"images": "fall", "act_num": 1},
        "onfloor": {"images": "angry", "act_num": 1, "frame_refresh": 0.1},
    }
    (root / "act_conf.json").write_text(json.dumps(conf), encoding="utf-8")
    action_dir = root / "action"
    action_dir.mkdir()
    for prefix, count in frames.items():
        for index in range(count):
            (action_dir / f"{prefix}_{index}.png").write_bytes(b"")
    return root


def test_frames_sorted_by_integer(tmp_path: Path):
    root = _write_pack(tmp_path / "pack", frames={"stand": 12})
    pack = load_pack(root)
    frames = pack.action("default").frames
    assert len(frames) == 12
    assert frames[9].name == "stand_9.png"
    assert frames[10].name == "stand_10.png"


def test_act_num_is_repeat_count(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 3},
        act_conf={"default": {"images": "stand", "act_num": 2, "frame_refresh": 0.1}},
    )
    pack = load_pack(root)
    seq = pack.action("default").animator().sequence()
    assert len(seq) == 6
    assert pack.action("default").animator().refresh_ms == 100


def test_missing_action_falls_back_to_default(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1},
        act_conf={
            "default": {"images": "stand", "act_num": 1},
            "angry": {"images": "nope", "act_num": 1},
        },
    )
    pack = load_pack(root)
    assert "angry" not in pack.actions
    assert pack.action("angry").name == "default"
    assert any("angry" in w for w in pack.warnings)


def test_missing_default_raises(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1},
        act_conf={"angry": {"images": "stand", "act_num": 1}},
    )
    with pytest.raises(CharacterPackError):
        load_pack(root)


def test_missing_pet_conf_raises(tmp_path: Path):
    root = tmp_path / "empty"
    root.mkdir()
    with pytest.raises(CharacterPackError):
        load_pack(root)


def test_random_action_uses_configured_groups(tmp_path: Path):
    root = _write_pack(
        tmp_path / "pack",
        frames={"stand": 1, "angry": 1},
        act_conf={
            "default": {"images": "stand", "act_num": 1},
            "angry": {"images": "angry", "act_num": 1},
        },
    )
    pack = load_pack(root)
    rng = random.Random(0)
    picks = {pack.random_action(rng) for _ in range(50)}
    assert picks <= {"default", "angry"}
    assert "default" in picks
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_character_pack.py -q`

Expected: FAIL，`No module named 'deskpet.character'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/character.py`：

```python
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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_character_pack.py -q`

Expected: `6 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/character.py apps/deskpet/tests/test_character_pack.py
git commit -m "feat(deskpet): load DyberPet character packs"
```

---

### Task 3: 身份反应与气泡限流

**Files:**
- Create: `apps/deskpet/src/deskpet/reactions.py`
- Test: `apps/deskpet/tests/test_reactions.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_reactions.py`：

```python
from __future__ import annotations

import json
import random
from pathlib import Path

from deskpet.reactions import BubblePolicy, IdentityReaction, ReactionBook, load_reactions


def _book(tmp_path: Path, *, cooldown_ms: int = 120_000, max_per_hour: int = 8) -> ReactionBook:
    path = tmp_path / "reactions.json"
    path.write_text(
        json.dumps(
            {
                "identities": {
                    "me": {
                        "display_name": "主人",
                        "greet_action": "default",
                        "switch_action": "angry",
                        "click_action": "angry",
                        "greet_lines": ["你回来了"],
                        "switch_lines": ["又见面了"],
                        "click_lines": ["别戳我"],
                    },
                    "unknown": {
                        "display_name": "客人",
                        "greet_lines": ["你好呀"],
                        "click_lines": [],
                    },
                },
                "fallback_identity": "unknown",
            }
        ),
        encoding="utf-8",
    )
    return load_reactions(
        path,
        policy=BubblePolicy(cooldown_ms=cooldown_ms, max_per_hour=max_per_hour),
        rng=random.Random(0),
    )


def test_resolve_known_and_unknown(tmp_path: Path):
    book = _book(tmp_path)
    assert book.resolve("me").display_name == "主人"
    assert book.resolve("stranger").display_name == "客人"
    assert book.resolve(None).display_name == "客人"


def test_unknown_key_without_fallback_entry_is_safe(tmp_path: Path):
    path = tmp_path / "reactions.json"
    path.write_text(json.dumps({"identities": {}}), encoding="utf-8")
    book = load_reactions(path, rng=random.Random(0))
    reaction = book.resolve("me")
    assert isinstance(reaction, IdentityReaction)
    assert reaction.greet_action == "default"


def test_cooldown_blocks_second_line(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=60_000)
    assert book.take_line("me", "greet", 0) == "你回来了"
    assert book.take_line("me", "greet", 30_000) is None
    assert book.take_line("me", "greet", 61_000) == "你回来了"


def test_hourly_cap(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=0, max_per_hour=2)
    assert book.take_line("me", "greet", 0) is not None
    assert book.take_line("me", "greet", 1) is not None
    assert book.take_line("me", "greet", 2) is None
    assert book.take_line("me", "greet", 3_600_001) is not None


def test_empty_pool_returns_none(tmp_path: Path):
    book = _book(tmp_path, cooldown_ms=0)
    assert book.take_line("unknown", "click", 0) is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_reactions.py -q`

Expected: FAIL，`No module named 'deskpet.reactions'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/reactions.py`：

```python
"""身份 → 动作/台词；气泡冷却与每小时上限。"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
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


def _parse_reaction(key: str, raw: dict) -> IdentityReaction:
    return IdentityReaction(
        key=key,
        display_name=str(raw.get("display_name") or key),
        greet_action=str(raw.get("greet_action") or "default"),
        switch_action=str(raw.get("switch_action") or "default"),
        click_action=str(raw.get("click_action") or "default"),
        greet_lines=tuple(str(x) for x in raw.get("greet_lines") or ()),
        switch_lines=tuple(str(x) for x in raw.get("switch_lines") or ()),
        click_lines=tuple(str(x) for x in raw.get("click_lines") or ()),
    )


def load_reactions(
    path: str | Path,
    policy: BubblePolicy | None = None,
    rng: random.Random | None = None,
) -> ReactionBook:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    identities = {key: _parse_reaction(key, value) for key, value in (raw.get("identities") or {}).items()}
    return ReactionBook(
        identities=identities,
        fallback_key=str(raw.get("fallback_identity") or "unknown"),
        policy=policy,
        rng=rng,
    )
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_reactions.py -q`

Expected: `5 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/reactions.py apps/deskpet/tests/test_reactions.py
git commit -m "feat(deskpet): add identity reactions with bubble throttling"
```

---

### Task 4: 状态机

**Files:**
- Create: `apps/deskpet/src/deskpet/state.py`
- Test: `apps/deskpet/tests/test_state_machine.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_state_machine.py`：

```python
from __future__ import annotations

import random
from pathlib import Path

from deskpet.ports import PresenceEvent
from deskpet.reactions import BubblePolicy, IdentityReaction, ReactionBook
from deskpet.state import StateConfig, StateMachine


def _machine(cooldown_ms: int = 0, max_per_hour: int = 100) -> StateMachine:
    book = ReactionBook(
        identities={
            "me": IdentityReaction(
                key="me",
                display_name="主人",
                greet_action="default",
                switch_action="angry",
                click_action="angry",
                greet_lines=("你回来了",),
                switch_lines=("又见面了",),
                click_lines=("别戳我",),
            ),
            "guest": IdentityReaction(key="guest", display_name="客人", switch_action="default"),
        },
        policy=BubblePolicy(cooldown_ms=cooldown_ms, max_per_hour=max_per_hour),
        rng=random.Random(0),
    )
    return StateMachine(book, StateConfig(absent_after_ms=60_000))


def _present(identity: str, ts: int = 0) -> PresenceEvent:
    return PresenceEvent(present=True, identity=identity, confidence=0.9, ts_ms=ts)


def test_absent_then_greeting():
    sm = _machine()
    assert sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0) is None
    decision = sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)
    assert decision.state == "nobody"
    assert decision.action == "sleep"

    decision = sm.handle_presence(_present("me", 61_000), 61_000)
    assert decision.state == "greeting"
    assert decision.action == "default"
    assert decision.bubble == "你回来了"
    assert sm.state == "greeting"


def test_identity_switch_reacts_with_new_action():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    decision = sm.handle_presence(_present("guest", 5_000), 5_000)
    assert decision.state == "reacting"
    assert decision.action == "default"
    assert sm.identity == "guest"


def test_click_reacts_but_not_while_dragging():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    decision = sm.handle_click(1_000)
    assert decision.state == "reacting"
    assert decision.action == "angry"
    assert decision.bubble == "别戳我"

    sm.handle_drag_start()
    assert sm.handle_click(2_000) is None


def test_drag_and_fall():
    sm = _machine()
    assert sm.handle_drag_start().action == "drag"
    assert sm.handle_drag_end().action == "fall"
    assert sm.state == "fallen"


def test_action_finished_goes_to_talking_when_bubble_open():
    sm = _machine()
    sm.handle_presence(_present("me", 0), 0)
    sm.handle_presence(_present("me", 0), 0)
    sm.on_bubble_shown()
    decision = sm.handle_action_finished()
    assert decision.state == "talking"
    assert sm.on_bubble_closed().state == "idle"


def test_no_repeat_greeting_within_same_session():
    sm = _machine(cooldown_ms=0)
    sm.handle_presence(PresenceEvent(False, None, 0.0, 0), 0)
    sm.handle_presence(PresenceEvent(False, None, 0.0, 60_000), 60_000)
    sm.handle_presence(_present("me", 61_000), 61_000)
    assert sm.handle_presence(_present("me", 62_000), 62_000) is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_state_machine.py -q`

Expected: FAIL，`No module named 'deskpet.state'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/state.py`：

```python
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
    state: str
    action: str | None = None
    bubble: str | None = None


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
            return Decision("greeting", reaction.greet_action, self._reactions.take_line(event.identity, "greet", now_ms))
        if event.identity != self.identity:
            self.identity = event.identity
            self.state = "reacting"
            reaction = self._reactions.resolve(event.identity)
            return Decision(
                "reacting", reaction.switch_action, self._reactions.take_line(event.identity, "switch", now_ms)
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
        return Decision("nobody", SLEEP_ACTION)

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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_state_machine.py -q`

Expected: `6 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/state.py apps/deskpet/tests/test_state_machine.py
git commit -m "feat(deskpet): add pure state machine"
```

---

### Task 5: 感知适配器

**Files:**
- Create: `apps/deskpet/src/deskpet/adapters/__init__.py`
- Create: `apps/deskpet/src/deskpet/adapters/null_perception.py`
- Create: `apps/deskpet/src/deskpet/adapters/http_perception.py`
- Create: `apps/deskpet/src/deskpet/adapters/null_context.py`
- Test: `apps/deskpet/tests/test_http_perception.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_http_perception.py`：

```python
from __future__ import annotations

import io
import json

from deskpet.adapters.http_perception import HttpPerception
from deskpet.adapters.null_perception import NullPerception


class _FakeResponse(io.BytesIO):
    def __init__(self, payload: dict | None, status: int = 200):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch(monkeypatch, handler):
    monkeypatch.setattr("urllib.request.urlopen", handler)


def test_null_perception_always_present():
    ev = NullPerception().poll()
    assert ev.present is True
    assert ev.identity == "unknown"


def test_http_requires_stable_polls(monkeypatch):
    payload = {"present": True, "identity": "me", "confidence": 0.9, "ts_ms": 1}
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(payload))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=2)
    assert source.poll() is None
    ev = source.poll()
    assert ev.identity == "me"
    assert ev.faces == 1


def test_http_identity_flip_resets_stability(monkeypatch):
    payloads = iter(
        [
            {"present": True, "identity": "me"},
            {"present": True, "identity": "guest"},
            {"present": True, "identity": "guest"},
        ]
    )
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(next(payloads)))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=2)
    assert source.poll() is None
    assert source.poll() is None
    assert source.poll().identity == "guest"


def test_http_errors_return_none(monkeypatch):
    def boom(*args, **kwargs):
        raise TimeoutError("sidecar down")

    _patch(monkeypatch, boom)
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    assert source.poll() is None

    _patch(monkeypatch, lambda *a, **k: _FakeResponse(None, status=500))
    assert source.poll() is None

    _patch(monkeypatch, lambda *a, **k: _FakeResponse({"present": "bad"}))
    source2 = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    assert source2.poll().present is True


def test_absent_payload_normalizes_identity(monkeypatch):
    payload = {"present": False, "identity": "me", "confidence": 0.0}
    _patch(monkeypatch, lambda *a, **k: _FakeResponse(payload))
    source = HttpPerception("http://127.0.0.1:8124/observe", stable_polls=1)
    ev = source.poll()
    assert ev.present is False
    assert ev.identity is None
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_http_perception.py -q`

Expected: FAIL，`No module named 'deskpet.adapters'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/adapters/__init__.py`：

```python
"""感知与上下文适配器。"""
```

`apps/deskpet/src/deskpet/adapters/null_perception.py`：

```python
"""无摄像头环境的感知实现：恒定"有人、未知身份"。"""

from __future__ import annotations

import time

from ..ports import PresenceEvent


class NullPerception:
    def poll(self) -> PresenceEvent | None:
        return PresenceEvent(
            present=True,
            identity="unknown",
            confidence=1.0,
            ts_ms=int(time.time() * 1000),
        )
```

`apps/deskpet/src/deskpet/adapters/http_perception.py`：

```python
"""轮询 sidecar 的 loopback HTTP 契约，做身份稳定化（去抖）。"""

from __future__ import annotations

import json
import logging
import time
import urllib.request

from ..ports import PresenceEvent

logger = logging.getLogger(__name__)


class HttpPerception:
    def __init__(
        self,
        endpoint: str,
        timeout_seconds: float = 2.0,
        stable_polls: int = 2,
        clock=time.time,
    ) -> None:
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._stable_polls = max(1, stable_polls)
        self._clock = clock
        self._last_key: str | None | object = object()
        self._stable = 0

    def poll(self) -> PresenceEvent | None:
        payload = self._fetch()
        if payload is None:
            self._last_key = object()
            self._stable = 0
            return None

        present = bool(payload.get("present"))
        identity = payload.get("identity") if present else None
        if not present:
            identity = None
        key = identity if identity is not None else "__absent__"

        if key == self._last_key:
            self._stable += 1
        else:
            self._last_key = key
            self._stable = 1
        if self._stable < self._stable_polls:
            return None

        return PresenceEvent(
            present=present,
            identity=identity,
            confidence=float(payload.get("confidence") or 0.0),
            ts_ms=int(payload.get("ts_ms") or self._clock() * 1000),
            faces=int(payload.get("faces") or 1),
        )

    def _fetch(self) -> dict | None:
        try:
            with urllib.request.urlopen(self._endpoint, timeout=self._timeout) as response:
                if getattr(response, "status", 200) != 200:
                    return None
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # sidecar 未启动/超时/坏 JSON 一律降级
            logger.warning("deskpet.perception: sidecar unavailable: %s", type(exc).__name__)
            return None
```

`apps/deskpet/src/deskpet/adapters/null_context.py`：

```python
"""MVP 的空上下文；V2 接 Companion 投影与 langTrack 摘要。"""

from __future__ import annotations

from typing import Any


class NullContext:
    def snapshot(self) -> dict[str, Any]:
        return {}
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_http_perception.py -q`

Expected: `6 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/adapters apps/deskpet/tests/test_http_perception.py
git commit -m "feat(deskpet): add null and http perception adapters"
```

---

### Task 6: Qt 宠物窗口

**Files:**
- Create: `apps/deskpet/src/deskpet/ui/__init__.py`
- Create: `apps/deskpet/src/deskpet/ui/pet_window.py`
- Create: `apps/deskpet/tests/conftest.py`
- Test: `apps/deskpet/tests/test_ui_smoke.py`

- [ ] **Step 1: 写测试夹具与冒烟测试**

`apps/deskpet/tests/conftest.py`：

```python
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
```

`apps/deskpet/tests/test_ui_smoke.py`：

```python
from __future__ import annotations

import json
from pathlib import Path

from deskpet.character import load_pack


def _pack(tmp_path: Path) -> Path:
    root = tmp_path / "pack"
    root.mkdir()
    (root / "pet_conf.json").write_text(
        json.dumps({"width": 98, "height": 98, "scale": 1.0, "random_act": []}), encoding="utf-8"
    )
    (root / "act_conf.json").write_text(json.dumps({"default": {"images": "stand", "act_num": 1}}), encoding="utf-8")
    action_dir = root / "action"
    action_dir.mkdir()
    (action_dir / "stand_0.png").write_bytes(b"")
    return root


def test_window_constructs_and_plays(qapp, tmp_path: Path):
    from deskpet.ui.pet_window import PetWindow

    window = PetWindow(load_pack(_pack(tmp_path)))
    window.play("default")
    assert window.width() == 98
    assert window.height() == 98
    window.close()
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ui_smoke.py -q`

Expected: FAIL，`No module named 'deskpet.ui'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/ui/__init__.py`：

```python
"""Qt 渲染层：窗口、气泡、托盘。"""
```

`apps/deskpet/src/deskpet/ui/pet_window.py`：

```python
"""无边框透明置顶窗：帧动画、拖拽、点击。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QWidget

from ..character import CharacterPack

_DRAG_THRESHOLD_PX = 4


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
        self._timer.start(animator.refresh_ms)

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

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._dragging = False
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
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

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        was_dragging = self._dragging
        self._press_global = None
        self._dragging = False
        if was_dragging:
            self.drag_ended.emit()
        else:
            self.clicked.emit()
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ui_smoke.py -q`

Expected: `1 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/ui apps/deskpet/tests/conftest.py apps/deskpet/tests/test_ui_smoke.py
git commit -m "feat(deskpet): add transparent pet window"
```

---

### Task 7: 气泡与托盘

**Files:**
- Create: `apps/deskpet/src/deskpet/ui/bubble.py`
- Create: `apps/deskpet/src/deskpet/ui/tray.py`
- Test: `apps/deskpet/tests/test_ui_bubble.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_ui_bubble.py`：

```python
from __future__ import annotations


def test_bubble_shows_text_and_emits_closed(qapp):
    from deskpet.ui.bubble import Bubble

    bubble = Bubble()
    closed: list[bool] = []
    bubble.closed.connect(lambda: closed.append(True))
    bubble.show_text("你回来了", anchor_x=200, anchor_y=300, duration_ms=50)
    assert bubble.isVisible()
    assert bubble.text() == "你回来了"
    bubble._timer.timeout.emit()
    assert closed == [True]
    assert not bubble.isVisible()
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ui_bubble.py -q`

Expected: FAIL，`No module named 'deskpet.ui.bubble'`

- [ ] **Step 3: 实现**

`apps/deskpet/src/deskpet/ui/bubble.py`：

```python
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

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, self.width() - 1, self.height() - 1, 10, 10)
        painter.fillPath(path, QColor(255, 255, 255, 235))
        painter.setPen(QColor(200, 200, 200))
        painter.drawPath(path)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._label.setGeometry(_PADDING_PX, _PADDING_PX, self.width() - 2 * _PADDING_PX, self.height() - 2 * _PADDING_PX)
```

`apps/deskpet/src/deskpet/ui/tray.py`：

```python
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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_ui_bubble.py -q`

Expected: `1 passed`

- [ ] **Step 5: 提交**

```powershell
git add apps/deskpet/src/deskpet/ui/bubble.py apps/deskpet/src/deskpet/ui/tray.py apps/deskpet/tests/test_ui_bubble.py
git commit -m "feat(deskpet): add speech bubble and tray menu"
```

---

### Task 8: 配置与组装

**Files:**
- Create: `apps/deskpet/src/deskpet/app.py`
- Create: `apps/deskpet/src/deskpet/__main__.py`
- Create: `apps/deskpet/config/deskpet.example.json`
- Create: `apps/deskpet/config/reactions.example.json`
- Modify: `.gitignore`
- Test: `apps/deskpet/tests/test_app_config.py`

- [ ] **Step 1: 写失败测试**

`apps/deskpet/tests/test_app_config.py`：

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from deskpet.app import AppConfigError, load_config


def _write(path: Path, overrides: dict | None = None) -> Path:
    raw = {
        "character": {"pack_dir": "pack", "scale": 1.0},
        "window": {"anchor": "bottom_right", "margin": [48, 48], "always_on_top": True},
        "perception": {
            "kind": "null",
            "endpoint": "http://127.0.0.1:8124/observe",
            "poll_seconds": 5,
            "absent_after_seconds": 60,
            "stable_polls": 2,
            "timeout_seconds": 2,
        },
        "bubble": {"duration_seconds": 6, "cooldown_seconds": 120, "max_per_hour": 8},
        "reactions": "reactions.json",
    }
    if overrides:
        for key, value in overrides.items():
            raw[key] = value
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def test_load_config_maps_units(tmp_path: Path):
    path = _write(tmp_path / "deskpet.json")
    cfg = load_config(path)
    assert cfg.perception_kind == "null"
    assert cfg.absent_after_ms == 60_000
    assert cfg.bubble_duration_ms == 6_000
    assert cfg.bubble_cooldown_ms == 120_000
    assert cfg.reactions_path == tmp_path / "reactions.json"


def test_unknown_perception_kind_rejected(tmp_path: Path):
    path = _write(
        tmp_path / "deskpet.json",
        {"perception": {"kind": "magic", "endpoint": "http://x", "poll_seconds": 5}},
    )
    with pytest.raises(AppConfigError):
        load_config(path)


def test_missing_config_raises(tmp_path: Path):
    with pytest.raises(AppConfigError):
        load_config(tmp_path / "nope.json")
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_app_config.py -q`

Expected: FAIL，`No module named 'deskpet.app'`

- [ ] **Step 3: 实现配置与组装**

`apps/deskpet/src/deskpet/app.py`：

```python
"""配置加载与运行组装。"""

from __future__ import annotations

import json
import logging
import random
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .adapters.http_perception import HttpPerception
from .adapters.null_context import NullContext
from .adapters.null_perception import NullPerception
from .character import load_pack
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
    )


def _place_window(window: PetWindow, cfg: AppConfig) -> None:
    screen = QApplication.primaryScreen().availableGeometry()
    margin_x, margin_y = cfg.margin
    window.move(screen.right() - window.width() - margin_x, screen.bottom() - window.height() - margin_y)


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
    rng = random.Random()

    app = QApplication.instance() or QApplication(sys.argv)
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
        if machine.state == "idle":
            QTimer.singleShot(rng.randint(_IDLE_MIN_MS, _IDLE_MAX_MS), idle_action)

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

    tray = build_tray(pack, toggle_paused, app.quit)
    if tray is None:
        logger.warning("deskpet: 系统托盘不可用，右键菜单仍可退出")

    poll_timer = QTimer()
    poll_timer.timeout.connect(poll)
    poll_timer.start(max(1, int(cfg.poll_seconds * 1000)))
    QTimer.singleShot(rng.randint(_IDLE_MIN_MS, _IDLE_MAX_MS), idle_action)

    return app.exec()


def _now_ms() -> int:
    import time

    return int(time.time() * 1000)
```

`apps/deskpet/src/deskpet/__main__.py`：

```python
"""CLI 入口：python -m deskpet / deskpet。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .app import AppConfigError, run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpet", description="Windows 桌面宠物")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parents[2] / "config" / "deskpet.json"),
        help="配置文件路径",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.config)
    except AppConfigError as exc:
        print(f"deskpet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: 写配置样例**

`apps/deskpet/config/deskpet.example.json`：

```json
{
  "character": {
    "pack_dir": "D:/AAAmyPrj/github/DyberPet-main/DyberPet-main/res/role/Kitty",
    "scale": 1.0
  },
  "window": { "anchor": "bottom_right", "margin": [48, 48], "always_on_top": true },
  "perception": {
    "kind": "null",
    "endpoint": "http://127.0.0.1:8124/observe",
    "poll_seconds": 5,
    "absent_after_seconds": 60,
    "stable_polls": 2,
    "timeout_seconds": 2
  },
  "bubble": { "duration_seconds": 6, "cooldown_seconds": 120, "max_per_hour": 8 },
  "reactions": "reactions.json"
}
```

`apps/deskpet/config/reactions.example.json`：

```json
{
  "identities": {
    "me": {
      "display_name": "主人",
      "greet_action": "default",
      "switch_action": "angry",
      "click_action": "angry",
      "greet_lines": ["你回来了", "刚看到你"],
      "switch_lines": ["又见面了"],
      "click_lines": ["别戳我"]
    },
    "unknown": {
      "display_name": "客人",
      "greet_action": "default",
      "switch_action": "default",
      "greet_lines": ["你好呀"],
      "click_lines": []
    }
  },
  "fallback_identity": "unknown"
}
```

- [ ] **Step 5: 忽略本地配置**

在 `.gitignore` 末尾追加：

```gitignore
# deskpet 本地配置（含本机绝对路径）
apps/deskpet/config/deskpet.json
apps/deskpet/config/reactions.json
```

- [ ] **Step 6: 运行测试**

Run: `uv run --package deskpet pytest apps/deskpet/tests/test_app_config.py -q`

Expected: `3 passed`

- [ ] **Step 7: 提交**

```powershell
git add apps/deskpet/src/deskpet/app.py apps/deskpet/src/deskpet/__main__.py apps/deskpet/config apps/deskpet/tests/test_app_config.py .gitignore
git commit -m "feat(deskpet): wire config and application entry"
```

---

### Task 9: 真机验收与文档同步

**Files:**
- Create: `apps/deskpet/README.md`
- Create: `apps/deskpet/docs/ROADMAP.md`
- Create: `apps/deskpet/docs/deskpet-tech.md`
- Create: `apps/deskpet/docs/architecture-flow.mmd`
- Modify: `README.md`（项目地图登记 deskpet）

- [ ] **Step 1: 复制本地配置并实跑**

```powershell
Copy-Item apps/deskpet/config/deskpet.example.json apps/deskpet/config/deskpet.json
Copy-Item apps/deskpet/config/reactions.example.json apps/deskpet/config/reactions.json
uv run --package deskpet deskpet
```

Expected：右下角出现 Kitty，可拖动、点击有反应，闲置时随机动作；关掉窗口或托盘退出。

- [ ] **Step 2: 逐条核对 spec §13 验收标准**

手工确认：拖拽/掉落、点击反应、60 秒无感知后（`kind=null` 时不会触发，需切 `http` 并停掉 sidecar 才能验证）——若无法验证 `nobody`，在 ROADMAP 标注"待 sidecar 接入后验证"，不得写成已通过。

- [ ] **Step 3: 写三处文档**

`apps/deskpet/README.md` 写明：启动命令、配置路径、`kind=null|http` 差异、不支持独占全屏、资源不入仓。

`apps/deskpet/docs/ROADMAP.md` 按 R5 格式追加执行记录（背景 / 已完成 / 实测验证 / 偏差说明 / 待办）。

`apps/deskpet/docs/deskpet-tech.md` 记录模块职责、端口契约、状态机表、配置字段。

`apps/deskpet/docs/architecture-flow.mmd` 画 `PerceptionSource → StateMachine → PetWindow/Bubble` 与 `CharacterPack → PetWindow` 的只读关系，节点名与源码符号一致。

- [ ] **Step 4: 登记项目地图**

在根 `README.md` 的项目地图表格中追加一行 `deskpet | apps/deskpet | Windows 桌面宠物（Companion 身体层）`。

- [ ] **Step 5: 全仓门禁**

```powershell
uv run ruff check apps/deskpet
uv run --package deskpet pytest apps/deskpet/tests -q
uv run pytest
```

Expected：ruff 无报错；deskpet 测试全绿；全仓测试无新增失败。

- [ ] **Step 6: 提交**

```powershell
git add apps/deskpet/README.md apps/deskpet/docs README.md
git commit -m "docs(deskpet): document MVP, roadmap and architecture"
```

---

## 自审

**Spec 覆盖检查**

| spec 条目 | 对应任务 |
|---|---|
| §5.1 CharacterPack / StateMachine / ReactionBook / ports / adapters / ui / app | Task 1–8 |
| §6.1 PresenceEvent 与去抖 | Task 1、Task 5 |
| §6.2 sidecar HTTP 契约 | Task 5 |
| §6.3 ContextProvider | Task 1（协议）+ Task 5（NullContext） |
| §6.4 SpeechSource | Task 1（协议）；MVP 由 `ReactionBook` 承担模板实现 |
| §7 状态机与时间常量 | Task 4、Task 8 |
| §8 配置 | Task 8 |
| §9 资源加载语义 | Task 2 |
| §10 错误处理与降级 | Task 2（包缺失）、Task 5（sidecar 降级）、Task 4（优先级） |
| §11 隐私边界 | 无采集代码，Task 9 README 说明 |
| §12 测试策略 | Task 1–8 测试 + Task 6 冒烟 |
| §13 验收标准 | Task 9 |
| §3.3 不做清单 | 计划中无对应任务（有意） |

**类型一致性**：`PresenceEvent(present, identity, confidence, ts_ms, faces)`、`Decision(state, action, bubble)`、`CharacterPack.action(name)`、`ReactionBook.take_line(identity, reason, now_ms)`、`StateMachine.handle_*` 在各任务间一致。

**已知偏差**：spec §6.4 定义 `SpeechSource` 协议，MVP 实际由 `ReactionBook.take_line` 承担模板表达；协议保留给 V2 的 LLM 实现，二者不冲突。
</content>
