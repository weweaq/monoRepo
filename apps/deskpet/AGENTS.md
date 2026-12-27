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
`config/deskpet.json`、`config/reactions.json`、`config/sidecar.json` 含本机绝对路径、姓名映射与个人偏好，已在根 `.gitignore` 排除；改默认行为要同步 `*.example.json`。

### 2.4 无持久化
不建数据库、不写日志文件、不缓存身份。运行时状态全在内存，退出即丢。

### 2.5 感知只走 loopback HTTP
不直接 import 识别库，不在桌宠进程里跑模型。sidecar 契约见 `docs/deskpet-tech.md` 第 4 节。

### 2.6 单帧动作要留可见时间
DyberPet 很多动作只有 1 帧，`PetWindow.play` 对单帧动作抬到 `_MIN_HOLD_MS=600`；改这个值需同步 `tests/test_ui_smoke.py`。

### 2.7 识别侧车不复刻模型与人脸库
`sidecar/face_observe.py` 只做抓帧与归一：用 cv2 取帧，POST 给 `GenericAgent/face_console` 的 `/api/recognize`，再按 `identity_map` 输出 `/observe`。禁止在 sidecar 里 import deepface、直连 PostgreSQL 或另建人脸库——登记与阈值口径只认 face_console。

- 摄像头独占：sidecar 运行期间 face_console 网页取不到流，排障先看 `/health` 的 `camera`/`console`
- 取帧或识别失败时 `/observe` 必须返回 503（不要返回 `present:false`），否则桌宠会把故障当「无人」而误睡
- 失败日志按 300 秒限频，避免每 1.5 秒刷屏

### 2.8 音乐只用 Windows MCI，不加音频依赖

`music.py` 通过 `ctypes` 调 `winmm.mciSendStringW` 播放，**不要**引入 pygame / QtMultimedia / pydub 等依赖（Essentials 不含 QtMultimedia，Addons 体积过大）。非 Windows 平台或 `music.enabled=false` 时必须退化为 no-op；播放失败只告警，不得中断状态机、气泡与动作。`Decision.music` 的 `None` 表示不改音频、空串表示停止当前音乐、非空表示播放该路径；换到未配音乐的身份必须停掉上一位的曲子（`app._apply_music`，有回归测试）。

## 3. 常用命令

```powershell
uv run --package deskpet deskpet
uv run --package deskpet pytest apps/deskpet/tests
uv run ruff check apps/deskpet
uv run --package deskpet python apps/deskpet/scripts/smoke_window.py
D:\softwares\miniconda\python.exe apps\deskpet\src\deskpet\sidecar\face_observe.py --config apps\deskpet\config\sidecar.json
```
