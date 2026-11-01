# AGENTS.md — deskpet 包级约定

> 本文件是 deskpet 的特有约定，与根 AGENTS.md 配合使用；冲突时以根为准。

## 1. 定位

Companion 体系的**身体层**：只把「旁边是谁」翻译成动作与台词并显示。不产生事实、不写库、不调 LLM。

## 2. 特有约定

### 2.1 内核不碰 Qt
`ports.py` / `character.py` / `reactions.py` / `state.py` 只允许标准库。Qt 只出现在 `ui/`、`app.py`、`__main__.py`。新增内核逻辑必须能在无 GUI 环境单测。

### 2.2 美术资源不进仓
DyberPet 角色包授权不明，**永不**把 `action/*.png`、`pet_conf.json`、`act_conf.json` 提交进仓。本机路径只写在 `config/deskpet.json`（gitignored）。

### 2.3 本机配置 gitignored
`config/deskpet.json` 与 `config/reactions.json` 含本机绝对路径与个人偏好，已在根 `.gitignore` 排除；改默认行为要同步 `*.example.json`。

### 2.4 无持久化
不建数据库、不写日志文件、不缓存身份。运行时状态全在内存，退出即丢。

### 2.5 感知只走 loopback HTTP
不直接 import 识别库，不在桌宠进程里跑模型。sidecar 契约见 `docs/deskpet-tech.md` 第 4 节。

### 2.6 单帧动作要留可见时间
DyberPet 很多动作只有 1 帧，`PetWindow.play` 对单帧动作抬到 `_MIN_HOLD_MS=600`；改这个值需同步 `tests/test_ui_smoke.py`。

## 3. 常用命令

```powershell
uv run --package deskpet deskpet
uv run --package deskpet pytest apps/deskpet/tests
uv run ruff check apps/deskpet
uv run --package deskpet python apps/deskpet/scripts/smoke_window.py
```
