# ROADMAP — deskpet 执行记录与进度

## 待办清单

- [x] 感知 sidecar（`face_observe` 抓帧 + 复用 `face_console` 识别 + `/observe`）落地（2026-11-02；真人唤醒待摄像头排障后复验）
- [ ] 接入 dev-console 受管服务（`services.json`），仪表盘一键启停/看日志
- [ ] V2：`SpeechSource` 换 LLM 表达，`ContextProvider` 接 Companion 投影与 langTrack 摘要
- [ ] 多显示器/不同缩放比下的定位复测（当前只按主屏探针）
- [ ] 打包为独立启动方式（避免依赖 `uv run`）

## 执行记录

### 2026-11-01 · MVP 落地与真机验收

**背景**：需要一个基于本机 DyberPet 角色资源、能按身份反应的桌面宠物，作为 Companion 体系的展示层；要求不破坏仓内既有功能、不写真实库、复用现有 uv workspace 环境。设计规格 `docs/superpowers/specs/2026-11-01-deskpet-design.md`，实施计划 `docs/superpowers/plans/2026-11-01-deskpet-mvp.md`。

**已完成**：

- 新建 `apps/deskpet` 成员：`ports` / `character` / `reactions` / `state` 纯内核（不依赖 Qt），`adapters`（null/http 感知、null 上下文），`ui`（宠物窗、气泡、托盘），`app` + `__main__` 组装
- 依赖用 `PySide6-Essentials>=6.8`（完整 `PySide6` 体积过大、下载过慢，Essentials 已够用）
- 配置文件样例 `config/deskpet.example.json` / `config/reactions.example.json`；本机实际配置与反应文件 gitignored
- 单步提交：`47c67ce` 端口契约 → `7f34034` 角色加载 → `e55306d` 身份反应 → `b6407fe` 状态机 → `de8a962` 感知适配器 → `ed04793` 宠物窗 → `d516f4b` 气泡与托盘 → `c31e46c` 配置与组装

**实测验证**（真机，2880×1800 @150%，DyberPet `Kitty` 角色包）：

| 验收项 | 结果 |
|---|---|
| 1. 右下角无边框透明角色 | 通过（截图确认，位置正确） |
| 2. 可拖动、松手有掉落动作 | 通过（窗口从 (2340,1173) 拖到 (2244,1107)，松手出现 `fall` 姿态） |
| 3. 点击有反应动作 | 通过（点击后 250ms 可见 `angry` 姿态；气泡未被冷却时显示台词） |
| 4. 无人沉睡 / 回来唤醒打招呼 | 通过（桩 sidecar 前 20s 返回无人 → 出现睡眠姿态与 Z 符号；之后返回 `me` → 站起并显示「你回来了」） |
| 5. 两个身份不同台词 | 通过（`me`「又见面了」/「你回来了」，`guest`「换人了」） |
| 6. 气泡冷却与每小时上限 | 单元测试覆盖；真机观察到冷却期内点击只出动作不出气泡 |
| 7. sidecar 停掉后继续运行 | 通过（杀桩后进程存活、点击仍有动作、无报错弹窗） |
| 8. ruff + pytest | 通过（见下） |

**偏差说明**：

- 真机首次启动窗口被推到屏幕外：`QScreen.availableGeometry()` 在本机返回物理尺寸，而 `move()` 用逻辑坐标。已在 `app._place_window` 用 `move(100,100)` + `GetWindowRect` 实测倍率反推逻辑坐标修复（仅 Windows 生效，其它平台回落 1.0）
- `reactions.example.json` 中 `unknown` 身份缺 `click_action` 且 `click_lines` 为空，点击无可见反馈。已补 `click_action: "angry"` 与两条台词，并加测试锁定该契约
- 单帧动作（`angry` / `fall` / `drag`，各仅 1 帧）按 `refresh_ms` 播完只有约 100ms，肉眼几乎看不到。`PetWindow.play` 已对单帧动作抬到最小 600ms 停留（`_MIN_HOLD_MS`），并加测试
- 未按计划把 `perception` 默认接到真实识别：MVP 默认 `null`（恒定有人/`unknown`），避免在无 sidecar 环境下启动即报错

**待办更新**：新增上表「待办清单」5 项；MVP 阶段不再回改设计规格。

### 2026-11-02 · 接入 face_observe 识别侧车（复用 face_console）

**背景**：`perception.kind=null` 下桌宠恒定「有人/unknown」，只在启动时叫一声，用户体感是「见到我不说话」。本机已有 `GenericAgent/face_console` 管理台（127.0.0.1:7861，VGG-Face + yunet，PostgreSQL 人脸库，已登记 `张威` 8 条向量），决定复用其识别能力，不在 mono 里重复建库或加载模型。

**已完成**：

- 新增 `src/deskpet/sidecar/face_observe.py`：cv2 抓帧（480 宽、JPEG）→ POST `face_console /api/recognize`（`demography=false`）→ 取最大人脸 → `identity_map` 归一 → `127.0.0.1:8124` 暴露 `/observe` 与 `/health`
- 失败语义：抓帧或 console 不可达时快照置空并返回 503，桌宠保持原状态；错误日志 300 秒限频
- 新增 `config/sidecar.example.json`；本机 `sidecar.json`（含姓名映射）与 `deskpet.json` 均 gitignored
- `pyproject.toml` 打包列表补 `deskpet.sidecar`；新增 `tests/test_face_observe.py`（8 条）
- 本机 `deskpet.json` 切到 `perception.kind=http`（poll 2s，timeout 3s）

**实测验证**：

| 项 | 结果 |
|---|---|
| face_console 状态 | 运行中，`ready=true`，VGG-Face + yunet，成员 `张威`（当前 8 / 旧版 4 / 本地图 8） |
| 识别链路（登记照） | 通过：`daily_selfies/2026-07-07_090325.jpg` → `name=张威, is_known=true, dist=0.331` → 映射 `me`，confidence 0.669 |
| sidecar `/health` | `{ok:true, camera:true, console:true}` |
| sidecar `/observe` | 正常返回 JSON；当前 `present=false, faces=0` |
| deskpet 切 http 后运行 | 通过：右下角正常显示，因 `present=false` 进入沉睡（Z 符号），证明 http 轮询与无人分支生效 |
| 单测 / lint | `39 passed`；`ruff check apps/deskpet` 通过 |

**偏差与阻塞**：

- 摄像头两路（索引 0 USB Camera、索引 1 Integrated Camera）连续预热 6 秒后仍为黑帧（平均灰度 0.1 / 4.3），Windows 隐私开关为 `Allow`、设备状态正常，判断为镜头物理遮挡（合盖/快门）或未对准人
- 因此「真人出现 → 唤醒打招呼」未能完成真机复验；识别正确性已用登记照绕过摄像头验证
- 待用户排除遮挡后，确认 `camera_index` 用 0 还是 1，再复验唤醒与身份切换

**待办更新**：勾掉 sidecar 项；保留 dev-console 纳管、V2、多显示器复测、独立打包 4 项。

### 2026-11-03 · face_observe 单帧漏检沿用最近有人结果（presence hold）

**背景**：侧车以约 1.5s 周期轮询，识别偶发漏检（单帧无人）会让桌宠的去抖被逐帧闪断，影响体验。

**已完成**：

- `face_observe.py` 新增 `apply_presence_hold`：无人但距上次「有人」快照 ≤ `presence_hold_seconds` 时沿用该快照（仅刷新 `ts_ms`）；超窗或从未有人则回落 absent
- 新增配置 `presence_hold_seconds`（默认 3.0），`sidecar.example.json` 同步示例；Observer 持 `_last_present` / `_last_present_ms` 锚点
- `tests/test_face_observe.py` 新增 4 条用例：窗口内沿用、超窗回落、无历史保持 absent、有人时刷新锚点

**实测验证**：`uv run --all-packages pytest -q` 全仓 2362 passed（含新增用例）；`ruff check apps packages tests` 通过。

**偏差说明**：无。

**待办更新**：不变。

### 2026-11-04 · 仓库体检：tech 配置表补 `window.anchor` 键

**背景**：例行仓库体检（repo-hygiene）做 R5 三处同步核查时发现，`deskpet-tech.md` §3 配置表列了 `character.*`、`window.margin`、`window.always_on_top` 等键，却漏了同为 `window` 段的 `anchor`；而 `app.py` 确实读取该键、`deskpet.example.json` 也确实写了该键。

**已完成**：

- `docs/deskpet-tech.md` §3 配置表补一行 `window.anchor` / `bottom_right` / 「仅记录，当前只实现右下角锚点」（`app.py:40,74` 只读入配置，`ui/pet_window.py` 未消费该值）

**实测验证**：`ruff check apps packages tests` 通过；`uv run --all-packages pytest -q` 全仓 2362 passed, 4 skipped；`node apps/mermaid-viewer/tests/check_prompt_logic.js` ALL PASS；`apps/deskpet/tests` 单跑 43 passed。

**偏差说明**：本次仅文档补漏，未改动源码与架构图（`anchor` 非架构组件级信息，不在 `.mmd` 中体现）。

**待办更新**：不变。

### 2026-11-05 · 仓库体检：tech §9 测试表补 presence hold 用例

**背景**：例行仓库体检（repo-hygiene）做 R5 三处同步核查时发现，`deskpet-tech.md` §9 测试表对 `test_face_observe.py` 的覆盖描述仍停留在追加 presence hold 之前的 8 类场景，而该文件实际已有 12 条用例（含 4 条 presence hold）。§4.1 已写入 presence hold 机制，§9 未跟上，属漏同步的文档节。

**已完成**：

- `docs/deskpet-tech.md` §9：`test_face_observe.py` 一行补「presence hold（窗口内沿用/超窗回落/无历史保持 absent/有人刷新锚点）（共 12 条）」

**实测验证**：`uv run --all-packages pytest apps/deskpet/tests -q` → 43 passed；`Select-String tests/test_face_observe.py -Pattern '^def test'` 计数 12，其中 presence hold 相关 4 条（文件行 92/102/109/116）。

**偏差说明**：本次仅文档补漏，未改动源码、架构图与 `*.example.json`（presence hold 不改变模块/数据流/依赖，`.mmd` 无对应节点或连线需同步）。

**待办更新**：不变。

### 2026-11-07 · 仓库体检：tech §9 测试表补 test_ports.py（漏同步的文档节）

**背景**：例行仓库体检（repo-hygiene）做 R5 三处同步核查时，将 `apps/deskpet/tests/` 实际文件清单（10 个 `test_*.py`）与 `deskpet-tech.md` §9 表格逐项比对，发现 `test_ports.py` 自 2026-11-01（提交 `47c67ce`）落地后从未进入 §9 表，属漏同步的文档节。

**已完成**：

- `docs/deskpet-tech.md` §9：表首补一行 `test_ports.py` → `PresenceEvent` 默认 `faces=1`；frozen 数据类字段取值（未断言 `FrozenInstanceError`）

**实测验证**：`Get-ChildItem apps/deskpet/tests/test_*.py` 计数 10，与 §9 表行数一致；`apps/deskpet/tests/test_ports.py` 2 条用例（`test_presence_event_defaults` / `test_presence_event_is_frozen`）；`src/deskpet/ports.py:9,15` 为 `@dataclass(frozen=True)` 与 `faces: int = 1`。

**偏差说明**：本次仅文档补漏，未改动源码（`ports.py` 契约未变）、架构图（`Ports` 子图已含 `ports.py` 节点，无新增模块/连线）与配置样例。

**遗留（待船长决定）**：`test_presence_event_is_frozen` 仅断言字段取值，未断言写入抛 `FrozenInstanceError`，测试名与断言强度不符。

### 2026-11-14 · 按身份播放背景音乐（识别到谁就放谁的歌）

**背景**：桌宠已通过 `face_observe` 识别身份，但只能换动作与台词。用户希望「认出某个人时自动播放对应音乐」，作为 Companion 身体层的听觉表达。

**已完成**：

- 新增 `src/deskpet/music.py`：`MusicPlayer` 用 Windows 自带 MCI（`ctypes` + `winmm.mciSendStringW`）播放，支持 mp3/wav 等格式，**零新增依赖**；`play/stop/close`，同曲不重启、换人先停再开、音量 0–100（内部换算 0–1000）；非 Windows 或 `enabled=false` 时 no-op，失败只告警
- `reactions.py`：`IdentityReaction` 新增 `music` 字段，`load_reactions` 把相对路径按反应文件目录解析为绝对路径
- `state.py`：`Decision` 新增 `music` / `stop_music`；唤醒打招呼与身份切换携带该身份音乐，进入 `nobody` 置位 `stop_music`
- `app.py`：`AppConfig` 新增 `music.enabled` / `music.volume` / `music.stop_on_absent`；`apply` 播放/停止音乐，`aboutToQuit` 释放 MCI 别名
- 配置样例同步：`deskpet.example.json` 增加 `music` 段，`reactions.example.json` 的 `me` 增加 `music` 示例；本机 `deskpet.json` 已加 `music` 段（`enabled=true, volume=60, stop_on_absent=true`）
- 测试：新增 `tests/test_music.py`（关闭 no-op、文件不存在跳过）；`test_reactions.py` 补相对/绝对路径解析；`test_state_machine.py` 补音乐随身份走与沉睡停乐；`test_app_config.py` 补 `music` 默认值与覆盖

**实测验证**：

- `uv run --package deskpet pytest apps/deskpet/tests -q` → 48 passed；`uv run ruff check apps/deskpet` 通过
- MCI 真机探针：临时生成 0.2s 440Hz WAV，`MusicPlayer(True, 20).play()` 返回 `True`、`current` 指向该文件，`stop()` 后 `current=None`，确认 `open/play/stop/close` 命令链在本机可用

**偏差说明**：

- 本机 `reactions.json` 尚未填 `music` 路径（不知道用户想给每个身份配哪首歌），当前行为与改动前一致；填入后即生效
- 选择 MCI 而非 QtMultimedia：`PySide6-Essentials` 不含 QtMultimedia，装 Addons 体积过大；MCI 零依赖且本机实测可用

**待办更新**：不变；新增「按身份配音乐」使用说明见 README「反应配置」。

### 2026-12-27 · 身份音乐收尾：无音乐身份停旧曲

**背景**：提交前复查发现，从有音乐身份切到 `music` 为空的身份时，`Decision.music=None`、`stop_music=False`，`app.apply` 两个分支都不进，上一位的音乐会继续播；与 README「换人时自动切到新身份的音乐」不符。这是 11-14 未提交改动里的收尾缺口。

**已完成**：

- 明确 `Decision.music` 约定：`None`=不改当前音频；空串=停止；非空=播放该路径。`StateMachine` 在唤醒/换人时原样携带 `reaction.music`，不再把空串折成 `None`
- 新增 `app._apply_music`：按上述约定驱动 `MusicPlayer`，`stop_music` 仍由 `music.stop_on_absent` 闸控；`apply` 改为调用它
- 测试：`test_state_machine.py` 增「换到无音乐身份 / 唤醒即无音乐身份」两例；`test_music.py` 增 `_apply_music` 的 play/stop、`None` 不改音频、离场开关三例

**实测验证**：`uv run --no-sync --package deskpet pytest apps/deskpet/tests -q` → **53 passed**（1.09s）；`uv run --no-sync ruff check apps/deskpet` → All checks passed!

**偏差说明**：不改配置键名、数据结构、架构节点；`architecture-flow.mmd` 的 `DEC → MP` 边不变。本机 `reactions.json` 仍未配音乐路径，实际听感验证待填歌后进行。

**待办更新**：不变；本批未提交改动在 2026-12-27 收尾并提交。

### 2026-12-27 · 补齐 11-07 体检三条小尾巴（presence hold 文档 + 测试断言）

**背景**：`docs/next-steps.md` P2 列出的 11-07 体检遗留：`test_face_observe.py` 的配置默认值断言缺 `threshold`/`jpeg_quality`/`presence_hold_seconds` 三项；`test_presence_event_is_frozen` 只断言字段取值未断言写入抛 `FrozenInstanceError`；`README.md` 未提 presence hold 机制。

**已完成**：

- `tests/test_face_observe.py`：`test_load_config_applies_defaults` 补 `threshold=0.68`、`jpeg_quality=85`、`presence_hold_seconds=3.0` 三条断言
- `tests/test_ports.py`：`test_presence_event_is_frozen` 补 `pytest.raises(FrozenInstanceError)`（写 `ev.faces = 2`）
- `README.md` 识别 sidecar 节补 presence hold 说明（窗口内沿用最近一次有人结果，超窗回落无人）
- `docs/deskpet-tech.md` §9 `test_ports.py` 行同步为已断言 `FrozenInstanceError`

**实测验证**：`uv run --no-sync --package deskpet pytest apps/deskpet/tests -q` → **53 passed**（0.77s）；`uv run --no-sync ruff check apps/deskpet` → All checks passed!

**偏差说明**：仅测试断言与文档，未改 `face_observe.py` / `ports.py` 源码与默认值；无接口/数据流变化，`architecture-flow.mmd` 无需改。

**待办更新**：11-07 体检三条小尾巴关闭。
