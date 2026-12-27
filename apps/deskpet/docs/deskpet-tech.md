# deskpet 技术说明

> 架构图单一真源：[architecture-flow.mmd](./architecture-flow.mmd)（本文不复述整图，只引用相对链接）
> 设计规格：`docs/superpowers/specs/2026-11-01-deskpet-design.md`

## 1. 定位与边界

deskpet 是 Companion 体系的**身体层**：只负责把「当前是谁在旁边」翻译成动作与台词并显示出来。

- 不产生事实、不写任何数据库、不调用 LLM
- 唯一外部 I/O 是轮询本地 sidecar 的 loopback HTTP 接口
- 角色美术资源**不进仓**（DyberPet 授权不明），只读本机磁盘上的角色包
- 与 withlanggraph / langTrack / Companion 的耦合全部留到 V2（通过 `SpeechSource` / `ContextProvider` 端口）

## 2. 分层

| 层 | 模块 | 依赖 | 职责 |
|---|---|---|---|
| 端口 | `ports.py` | 仅标准库 | `PresenceEvent` 与三个 Protocol |
| 纯内核 | `character.py` / `reactions.py` / `state.py` | 仅标准库 | 资源加载、身份反应与限流、状态机；全部可单测 |
| 音频输出 | `music.py` | 标准库（ctypes + winmm） | 按身份播放/停止背景音乐；Windows MCI，非 Windows 退化 no-op |
| 适配器 | `adapters/*.py` | 标准库 | `null` / `http` 感知、`NullContext` |
| 渲染 | `ui/*.py` | PySide6 | 宠物窗、气泡、托盘 |
| 组装 | `app.py` / `__main__.py` | PySide6 | 配置加载、Qt 事件接线、入口 |
| 感知侧车 | `sidecar/face_observe.py` | 标准库 + cv2 | 抓帧、调用 `face_console`、暴露 `/observe`；独立进程，不在桌宠内运行 |

内核层不 import Qt，`state.py` 的所有转移都能在无 GUI 环境下测试（`tests/test_state_machine.py`）。

## 3. 配置

`--config` 指向 JSON，默认 `apps/deskpet/config/deskpet.json`（本地文件，gitignored；样例为 `config/deskpet.example.json`）。

| 键 | 默认 | 说明 |
|---|---|---|
| `character.pack_dir` | 空（必填） | DyberPet 角色包根目录 |
| `character.scale` | `1.0` | 覆盖角色包内的 `scale` |
| `window.anchor` | `bottom_right` | 仅记录，当前只实现右下角锚点 |
| `window.margin` | `[48, 48]` | 右下角留白（Qt 逻辑坐标） |
| `window.always_on_top` | `true` | 仅记录，窗口始终置顶 |
| `perception.kind` | `null` | `null` / `http`，非法值启动即报错 |
| `perception.endpoint` | `http://127.0.0.1:8124/observe` | sidecar 契约地址 |
| `perception.poll_seconds` | `5` | 轮询间隔 |
| `perception.absent_after_seconds` | `60` | 连续无人多久进入沉睡 |
| `perception.stable_polls` | `2` | 身份去抖次数 |
| `perception.timeout_seconds` | `2` | 单次请求超时 |
| `bubble.duration_seconds` | `6` | 气泡停留时长 |
| `bubble.cooldown_seconds` | `120` | 两次气泡最小间隔 |
| `bubble.max_per_hour` | `8` | 每小时气泡上限 |
| `music.enabled` | `true` | 音乐总开关；关闭后 `MusicPlayer` 全部 no-op |
| `music.volume` | `60` | 音量 0–100（MCI 内部换算到 0–1000） |
| `music.stop_on_absent` | `true` | 进入 `nobody` 时是否停止音乐 |
| `reactions` | `reactions.json` | 相对配置文件目录 |

反应文件（`reactions.example.json`）结构：`identities.<key>.{display_name, greet_action, switch_action, click_action, greet_lines, switch_lines, click_lines, music}` + `fallback_identity`。缺省 `*_action` 一律回落 `default`；`switch_lines` 为空时回落 `greet_lines`；`music` 为空表示该身份不播放音乐，相对路径以反应文件所在目录为基准解析为绝对路径。

sidecar 配置独立成 `config/sidecar.json`（gitignored，样例 `sidecar.example.json`）：

| 键 | 默认 | 说明 |
|---|---|---|
| `camera_index` | `0` | OpenCV 摄像头索引（`CAP_DSHOW`） |
| `capture_width` | `480` | 抓帧后缩放宽，降低上传与推理开销 |
| `interval_seconds` | `1.5` | 抓帧+识别周期 |
| `console_url` | `http://127.0.0.1:7861` | face_console 地址，实际请求 `/api/recognize` |
| `threshold` | `0.68` | 透传给 face_console 的 cosine 阈值 |
| `observe_port` | `8124` | `/observe` 监听端口（仅 127.0.0.1） |
| `jpeg_quality` | `85` | 上传 JPEG 质量 |
| `presence_hold_seconds` | `3.0` | 单帧漏检时沿用最近一次「有人」结果的最长时长（秒） |
| `identity_map` | `{}` | face_console 姓名 → deskpet 身份 key（如 `{"张威": "me"}`） |

## 4. 感知契约

sidecar 只需实现 `GET /observe` 返回 JSON：

```json
{"present": true, "identity": "me", "confidence": 0.95, "ts_ms": 1710000000000, "faces": 1}
```

- 身份由 sidecar 归一成稳定 key（如 `me` / `unknown`），deskpet 不认脸
- `HttpPerception.poll()` 对 `identity`（无人时为 `__absent__`）做 `stable_polls` 次连续确认，未达次数返回 `None`
- 请求失败/超时/坏 JSON 一律返回 `None`，只 `logger.warning`，不影响主循环（验收项 7）

### 4.1 face_observe 实现（`sidecar/face_observe.py`）

链路：摄像头 → `FrameSource.grab_data_url`（cv2 抓帧、缩到 480 宽、JPEG→dataURL）→ `ConsoleClient.recognize`（POST `face_console` 的 `/api/recognize`，`demography=false`）→ `snapshot_from_response`（`pick_face` 取最大人脸，`identity_map` 命中且 `is_known` 才映射，否则 `unknown`，`confidence = 1 - distance`）→ `Observer` 持有最新快照 → `GET /observe`。

- 进程独立：只依赖标准库 + cv2，不 import deepface、不读人脸库；识别与登记都在 `GenericAgent/face_console`
- **presence hold**：`Observer._poll_once` 通过 `apply_presence_hold` 在单帧漏检时沿用最近一次「有人」快照（仅刷新 `ts_ms`），最长保持 `presence_hold_seconds`（默认 3.0）；超过窗口或从未有人则回落 `absent`，避免桌宠去抖被逐帧闪断卡住
- `GET /health` 返回 `{ok, camera, console}`，用于排障
- 抓帧失败或 face_console 不可达：快照置空，`/observe` 返回 503 → `HttpPerception` 得到 `None`，桌宠保持原状态
- 失败日志按 300 秒限频，避免每 1.5 秒刷一条
- 摄像头独占：sidecar 运行期间 face_console 网页无法再打开摄像头

## 5. 状态机

状态：`idle` / `greeting` / `reacting` / `talking` / `dragging` / `fallen` / `nobody`。

| 输入 | 转移 | 输出 `Decision` |
|---|---|---|
| `handle_presence` 无人满 `absent_after_ms` | `*` → `nobody` | `sleep` 动作 + `stop_music=True` |
| `handle_presence` 有人且状态为 `nobody` | `nobody` → `greeting` | `greet_action` + greet 台词 + 身份 `music`（未配则空串） |
| `handle_presence` 有人且身份变化 | `*` → `reacting` | `switch_action` + switch 台词 + 身份 `music`（未配则空串） |
| `handle_click`（`dragging`/`nobody` 时忽略） | → `reacting` | `click_action` + click 台词（气泡已开则不抢） |
| `handle_drag_start` / `handle_drag_end` | → `dragging` / `fallen` | `drag` / `fall` |
| `handle_action_finished` | 气泡开 → `talking`；否则 `idle` | `idle` 时回 `default` |
| `on_bubble_closed` | → `idle` | `default` |

气泡优先级：身份切换 > 打招呼 > 点击；气泡显示期间只允许身份切换抢占，因此无需额外队列（点击仅保留动作）。

## 6. 反应与限流

`ReactionBook.take_line(identity, reason, now_ms)` 同时受两道闸门约束：

1. 距上次气泡不足 `cooldown_ms` → 拒绝
2. 最近 1 小时已发满 `max_per_hour` → 拒绝

命中后记录时间戳并返回随机台词；`resolve()` 对未知身份回落 `fallback_identity`，连 fallback 都没配时返回安全默认值。

### 6.1 身份音乐（`music.py`）

- 反应配置中的 `music` 在 `load_reactions` 阶段解析为绝对路径；状态机只在「唤醒打招呼」与「身份切换」两种 `Decision` 上携带 `music`，点击不触发
- `Decision.music` 三种取值：`None` 不改音频；空串停止当前音乐；非空播放该路径。状态机在唤醒/换人时原样携带 `reaction.music`，所以换到未配音乐的身份会停掉上一位的曲子；唯一消费点是 `app._apply_music`，点击等无音乐决策不会碰音频
- `MusicPlayer.play(path)` 用 Windows MCI（`winmm.mciSendStringW`）播放：`open <path> type <waveaudio|mpegvideo> alias deskpet_bgm` → `setaudio ... volume to volume*10` → `play ... from 0`
- 同一文件已在播放时不重启；换人时先 `stop` 再打开新文件，保证同时只有一首背景音乐
- 文件不存在、打开/播放失败只 `logger.warning`，不抛异常、不影响动作与气泡；非 Windows 平台 `play()` 直接返回 `False`
- `Decision.stop_music` 在进入 `nobody` 时置位，`app._apply_music` 按 `music.stop_on_absent` 决定是否 `MusicPlayer.stop()`；退出时 `app.aboutToQuit` 调 `close()` 释放 MCI 别名

## 7. 渲染

### 7.1 宠物窗（`ui/pet_window.py`）

- `FramelessWindowHint | WindowStaysOnTopHint | Tool` + `WA_TranslucentBackground`
- 帧序来自 `Animator.sequence()`（`frames × act_num`），按 `refresh_ms` 推进
- **单帧动作最小停留 600ms**：`angry` / `fall` / `drag` 等动作只有 1 帧，按 `refresh_ms` 播完仅约 100ms，肉眼几乎看不到，故单帧时把定时器间隔抬到 600ms
- 拖拽阈值 4px（`_DRAG_THRESHOLD_PX`），松手发 `drag_ended`

### 7.2 高 DPI 定位（`app._place_window`）

Windows 150% 缩放下 `move()` 的入参是 Qt 逻辑坐标，而部分环境的 `QScreen.availableGeometry()` 返回物理尺寸，直接用会把窗口推到屏幕外。实现用 1 像素探针实测倍率：

1. `window.move(100, 100)`，用 `ctypes.windll.user32.GetWindowRect` 读物理 left
2. `ratio = left / 100`，得到逻辑→物理倍率（取不到则按 1.0）
3. 目标坐标 = `availableGeometry 宽高 / ratio - 窗口尺寸 - margin`

仅 Windows 走 `GetWindowRect`，其它平台直接回落 1.0。

### 7.3 气泡（`ui/bubble.py`）

最大宽度 260px（内边距 10），白底圆角 + 浅灰描边，锚点为宠物窗水平中心、垂直上移 8px，`duration_ms` 后隐藏并发 `closed`。

### 7.4 托盘（`ui/tray.py`）

菜单两项：`暂停感知`（勾选后跳过 `poll`）、`退出`。托盘不可用时仅告警，右键菜单路径仍可退出。

## 8. 角色包格式（DyberPet 兼容）

实测口径：

- `act_num` 是**播放次数**，不是帧数
- 帧文件名数字后缀按整数排序（`_10` 必须排在 `_9` 之后）
- `frame_refresh` 缺省 0.2s
- 动作缺帧会被跳过并记 warning；缺 `default` 直接报错

## 9. 测试

| 文件 | 覆盖 |
|---|---|
| `test_ports.py` | `PresenceEvent` 默认 `faces=1`；frozen 数据类字段取值 + 写入抛 `FrozenInstanceError` |
| `test_character_pack.py` | 整数帧序、`act_num` 语义、缺动作回落、缺 `default` 报错 |
| `test_reactions.py` | 身份查表、未知回落、冷却、每小时上限、空台词池、`music` 相对路径解析、随仓 example 的点击反应契约 |
| `test_state_machine.py` | 无人→沉睡→唤醒→打招呼、身份切换、点击、拖拽/掉落、气泡期间的状态、`Decision` 携带身份音乐与 `stop_music`、换到/唤醒到无音乐身份时返回空串 |
| `test_http_perception.py` | 正常返回、超时、非 200、坏 JSON、去抖 |
| `test_face_observe.py` | 无人/已登记/未登记/陌生/小人脸判定、最大人脸选择、置信度截断、presence hold（窗口内沿用/超窗回落/无历史保持 absent/有人刷新锚点）、配置默认值（共 12 条） |
| `test_app_config.py` | 配置解析、`music` 段默认值与覆盖、非法值 |
| `test_music.py` | 关闭时 no-op、音频文件不存在时跳过播放、`_apply_music` 的 play/stop、`music=None` 不改音频、`stop_on_absent` 开关 |
| `test_ui_smoke.py` / `test_ui_bubble.py` | offscreen 构建、单帧最小停留、气泡文本 |

## 10. 已知限制

- 全屏独占（DirectX exclusive）场景下置顶会失效
- 角色美术资源不入库，克隆后需自行准备 `pack_dir`（见 `config/deskpet.example.json`）
- 识别链路依赖 `face_console` 在 7861 运行；sidecar 只做抓帧与归一，不内嵌模型
- 摄像头被遮挡/关闭时只能拿到黑帧，sidecar 会判定「无人」，桌宠进入沉睡
- 摄像头独占：sidecar 运行期间 face_console 网页无法取流
- 托盘「暂停感知」只跳过轮询，不关闭窗口动画
- 音乐播放依赖 Windows MCI（`winmm`），非 Windows 平台自动退化为不播放；MCI 对个别编码/长路径的兼容性取决于系统解码器，失败只告警
