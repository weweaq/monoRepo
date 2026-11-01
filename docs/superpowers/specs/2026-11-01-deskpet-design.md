# deskpet 桌宠 MVP：设计与实施规格

> 日期：2026-11-01
> 定位：Companion 体系的**身体层**（展示与交互），不是新的智能体。
> 关联：`docs/companion-dsh-bili-whale-gap-analysis.md` §3.18（身体层，当前不渲染）、
> `docs/companion-lifecycle.md` §6（信任边界）、`docs/companion-self-memory-design.md` §2.3（P-8 展示层无权创造事实）。

## 1. 一句话设计

一个独立的 PySide6 桌面应用：读取 DyberPet 角色资源渲染置顶透明窗口，通过可替换的感知端口判断"有没有人、是谁"，按身份切换动作与气泡；自身不含任何事实生产逻辑，只消费端口输出。

## 2. 背景与定位

mono 已有一套 Companion 自我记忆体系（`data/companion.db` 为唯一事实源，事件投影出关系/Mood/承诺/目标）。该体系明确写着：

- 内部状态 `day_phase` / `availability` / `activity_state` "未来可以驱动桌宠，但当前不渲染"；
- "桌宠 / Live2D / TTS 未接入"。

本 spec 只做"渲染与交互"这一层，补齐身体层的第一块。**不新增 Agent Runtime，不写任何数据库，不产生事实。**

## 3. 目标与非目标

### 3.1 MVP 目标（三条核心假设）

1. 能识别不同的人，并给出不同反应；
2. 没人时有自己的状态（睡觉），人回来会醒并打招呼；
3. 能说话（气泡），且不烦人。

### 3.2 MVP 做

- 置顶、无边框、透明背景窗口；按 `pet_conf.json` 尺寸缩放
- 待机随机动作、拖拽、松手掉落、点击反应
- 无人沉睡 / 有人唤醒
- 按身份切换动作与台词（具名身份 + 未知人）
- 模板气泡，带冷却与每小时上限
- 托盘右键：暂停感知 / 退出

### 3.3 MVP 不做

- 自由漫游、物理、多屏吸附
- 背包 / 商店 / 任务 / 养成数值（DyberPet 的那半套）
- LLM 对话、TTS、Live2D
- 情绪识别、多人脸同时识别
- 多角色切换、角色商店
- 写 `companion.db` / `langTrack.db`（本版只读端口，默认不读）

## 4. 关键决策

| 决策 | 选择 | 理由 |
|---|---|---|
| D1 感知运行方式 | **独立 sidecar 进程 + loopback HTTP** | mono 为 Python 3.13 且无 deepface/TF；把识别器放到用户已跑通的环境，桌宠保持轻量；换识别器只换 sidecar |
| D2 美术资源 | **不复制进仓**，配置指向本地 DyberPet 目录 | 第三方美术授权不明；个人自用不分发；避免仓库体积与版权风险 |
| D3 内核分层 | **纯逻辑内核（无 Qt）+ Qt 仅渲染** | 状态机与资源加载可单测；Qt 只做冒烟 |
| D4 事实边界 | **只消费端口，不写库、不造事实** | 遵守 Companion P-8；避免展示层污染事实源 |
| D5 资源格式 | **直接读 DyberPet 的 `pet_conf.json` / `act_conf.json` / `action/*.png`** | 已实测格式可直读，社区角色包可复用，无需改 DyberPet 代码 |

## 5. 架构

### 5.1 单元职责

| 单元 | 职责 | 依赖 |
|---|---|---|
| `character.CharacterPack` | 读角色包，产出"动作名 → 帧序列 + 帧间隔 + 是否位移" | 仅标准库 |
| `state.StateMachine` | 消费感知与交互事件，输出当前动作与待说话意图 | `character` 的动作名集合 |
| `reactions.ReactionBook` | 身份 → 显示名/台词/动作；气泡冷却与限流 | 配置 |
| `ports` | 定义 `PerceptionSource` / `ContextProvider` / `SpeechSource` 协议与事件类型 | 无 |
| `adapters.HttpPerception` | 轮询 sidecar，做去抖，产出 `PresenceEvent` | `ports` |
| `adapters.NullPerception` | 恒定"有人、未知身份"，用于无摄像头场景 | `ports` |
| `adapters.NullContext` | MVP 的空上下文 | `ports` |
| `ui.PetWindow` | 无边框透明置顶窗、拖拽、点击 | Qt |
| `ui.Bubble` | 气泡窗口与自动消失 | Qt |
| `ui.Tray` | 托盘菜单（暂停感知/退出） | Qt |
| `app` | 组装：感知 → 状态机 → 窗口/气泡 | 全部 |

依赖方向：`ui → state → character`，`app → adapters → ports`；`state` 与 `character` 不得 import Qt。

### 5.2 目录

```
apps/deskpet/
├─ pyproject.toml                 # name = "deskpet"
├─ README.md
├─ config/
│  ├─ deskpet.example.json
│  └─ reactions.example.json
├─ src/deskpet/
│  ├─ __init__.py
│  ├─ __main__.py                 # CLI 入口
│  ├─ app.py
│  ├─ character.py
│  ├─ state.py
│  ├─ reactions.py
│  ├─ ports.py
│  ├─ adapters/
│  │  ├─ __init__.py
│  │  ├─ null_perception.py
│  │  ├─ http_perception.py
│  │  └─ null_context.py
│  └─ ui/
│     ├─ __init__.py
│     ├─ pet_window.py
│     ├─ bubble.py
│     └─ tray.py
└─ tests/
   ├─ test_character_pack.py
   ├─ test_state_machine.py
   ├─ test_reactions.py
   └─ test_http_perception.py
```

运行时配置 `config/deskpet.json` 与 `config/reactions.json` 为本地文件，加入 `.gitignore`；仓内只保留 `*.example.json`。

## 6. 接口契约

### 6.1 感知端口

```python
@dataclass(frozen=True)
class PresenceEvent:
    present: bool
    identity: str | None      # 具名 key；未知人固定为 "unknown"；无人为 None
    confidence: float
    ts_ms: int
    faces: int = 1

class PerceptionSource(Protocol):
    def poll(self) -> PresenceEvent | None: ...
    # 返回 None 表示"本次无有效信息"（sidecar 超时/未启动），状态机保持现状
```

`HttpPerception` 的稳定化规则：连续 `stable_polls` 次得到同一 `identity` 才产出事件；身份跳变需重新计数，避免 deepface 单帧抖动触发反复打招呼。

### 6.2 sidecar HTTP 协议（唯一跨进程契约）

`GET {endpoint}` → `200 application/json`

```json
{"present": true, "identity": "me", "confidence": 0.87, "faces": 1, "ts_ms": 1793500000000}
```

- `present=false` 时 `identity` 必须为 `null`
- 无法判定身份但有人 → `identity="unknown"`
- `GET {endpoint}/health` → `200 {"ok": true}`
- 非 200、超时、JSON 解析失败 → 客户端视为 `None`，不得抛到 UI 线程

sidecar 不属于本 spec 的实现范围；本 spec 只冻结契约，MVP 可用 `NullPerception` 或任意满足契约的桩。

### 6.3 上下文端口（预留）

```python
class ContextProvider(Protocol):
    def snapshot(self) -> dict[str, Any]: ...
    # 预留：Companion 投影（day_phase/availability/mood）、langTrack 当日摘要、
    # 其它软件状态。MVP 实现为 NullContext，返回 {}。
```

### 6.4 表达端口（预留）

```python
class SpeechSource(Protocol):
    def line_for(self, identity: str, reason: str) -> str | None: ...
```

MVP 实现 `TemplateSpeech`（读 `reactions.json` 的台词池）；V2 换成 LLM 实现时，`StateMachine` 与 UI 不改。

## 7. 状态机

### 7.1 状态

| 状态 | 动作 | 说明 |
|---|---|---|
| `nobody` | `sleep` | 连续无人超过 `absent_after_seconds` |
| `idle` | `random_act` 池随机 | 有人、无事件 |
| `greeting` | 身份的 `greet_action` | 从 `nobody` 回到有人，每次会话一次（会话 = 一次"无人→有人"到再次无人） |
| `reacting` | 身份的 `switch_action` | 身份发生变化或点击 |
| `talking` | `talk_action`（缺省回落 `default`） | 气泡显示中 |
| `dragging` | `drag` | 拖拽中 |
| `fallen` | `fall` → `idle` | 松手 |

### 7.2 转移

| 当前 | 事件 | 下一 | 副作用 |
|---|---|---|---|
| 任意 | 拖拽开始 | `dragging` | 暂停随机动作 |
| `dragging` | 松手 | `fallen` | 掉落动画后回 `idle` |
| `nobody` | `present && identity != None` | `greeting` | 气泡（受冷却与限流约束） |
| `idle` | `identity` 改变 | `reacting` | 按新身份切换动作与台词 |
| `idle` | 无人持续 ≥ `absent_after_seconds` | `nobody` | 切 `sleep` |
| `idle` | 点击 | `reacting` | 随机互动动作，不强制说话 |
| `greeting` / `reacting` | 动作播放完 | `talking` 或 `idle` | 气泡未过期则 `talking`，否则 `idle` |
| `talking` | 气泡到期 | `idle` | 恢复随机动作 |

气泡与动作并行：进入 `greeting` / `reacting` 时**立即显示气泡**，不等待动画播完——动画用来掩盖感知延迟，气泡用来证明"它认得我"。

### 7.3 时间常量（默认值，均可配）

`poll_seconds=5`、`absent_after_seconds=60`、`stable_polls=2`、`bubble.duration_seconds=6`、`bubble.cooldown_seconds=120`、`bubble.max_per_hour=8`。

## 8. 配置

### 8.1 `config/deskpet.json`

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
  "bubble": { "duration_seconds": 6, "cooldown_seconds": 120, "max_per_hour": 8 }
}
```

`perception.kind ∈ {"null", "http"}`。`null` 用于无摄像头环境，行为等同"一直有人、身份 unknown"。

### 8.2 `config/reactions.json`

```json
{
  "identities": {
    "me": {
      "display_name": "主人",
      "greet_action": "default",
      "switch_action": "angry",
      "greet_lines": ["你回来了", "刚看到你"],
      "click_lines": ["别戳我"]
    },
    "unknown": {
      "display_name": "客人",
      "greet_action": "default",
      "switch_action": "default",
      "greet_lines": ["你好呀"]
    }
  },
  "fallback_identity": "unknown"
}
```

规则：sidecar 返回的 key 未在 `identities` 中登记时，一律按 `fallback_identity` 处理；`fallback_identity` 也未登记时使用内置兜底台词，且不播放打招呼动作。

## 9. 资源加载契约（DyberPet 格式实测语义）

- `pet_conf.json`：`width` / `height` / `scale` / `refresh` / `interact_speed`；动作键 `default` / `up` / `down` / `left` / `right` / `drag` / `fall` / `on_floor`；`random_act` 列表含 `name` / `act_list` / `act_prob` / `act_type`。
- `act_conf.json`：动作名 → `images`（帧文件名前缀）、`act_num`（**动作播放次数，不是帧数**）、`frame_refresh`（每帧间隔秒）、`need_move`、`direction`。
- 帧文件：`action/{images}_{n}.png`，按 `n` 的**整数序**加载（`_10` 必须排在 `_9` 之后）。
- 缺失动作：引用存在但目录下无帧 → 记 warning，回落 `default`；`default` 缺失 → 启动失败并给出明确报错。

## 10. 错误处理与降级

| 场景 | 行为 |
|---|---|
| 角色包目录不存在 / `pet_conf.json` 缺失 | 启动即失败，stderr 打印期望路径，退出码 2 |
| 单个动作帧缺失 | 该动作回落 `default`，记 warning，不中断 |
| sidecar 超时 / 未启动 / 返回异常 | `poll()` 返回 `None`，保持当前状态；限频日志（≥5 分钟一条） |
| 气泡队列满 | 丢弃最低优先级（点击台词 < 打招呼 < 身份切换） |
| 托盘不可用（无托盘环境） | 记 warning，右键菜单作为退出入口 |

任何异常都不得传到 Qt 事件循环；UI 线程只做渲染。

## 11. 隐私与信任边界

- deskpet **不采集图像**：摄像头由 sidecar 独占，deskpet 只接收 `present` / `identity` / `confidence`。
- 不落盘人脸、不保存帧、不写任何数据库。
- 日志只记录身份 key 与状态迁移，沿用现有本地日志保留窗口（7 天）。
- 展示层无权创造事实：气泡文案只能来自 `reactions.json`（MVP）或后续 `SpeechSource`；若未来引用事实（待办、睡眠），必须来自 `ContextProvider` 的 trusted 投影，不得由 UI 自行推断。

## 12. 测试策略

| 测试 | 内容 |
|---|---|
| `test_character_pack.py` | 合成角色包落 tmp：帧整数序（`_10` 在 `_9` 后）、`act_num` 播放次数语义、缺失动作回落、`default` 缺失报错 |
| `test_state_machine.py` | 无人→有人→greeting→talking→idle；身份切换→reacting；拖拽→fallen→idle；`absent_after` 触发 nobody；去抖后不重复打招呼 |
| `test_reactions.py` | 身份查表、未知回落、冷却、每小时上限、队列优先级丢弃 |
| `test_http_perception.py` | 假 HTTP 服务：正常返回、超时、非 200、坏 JSON、去抖计数 |
| Qt 冒烟 | `QT_QPA_PLATFORM=offscreen` 创建窗口与气泡，不渲染像素、不做截图断言 |

## 13. 验收标准

1. `uv run --package deskpet deskpet` 能在桌面右下角出现无边框透明角色。
2. 可拖动，松手有掉落动作，不卡顿。
3. 点击有反应动作。
4. 连续 `absent_after_seconds` 无人 → 切 `sleep`；有人回来 → 唤醒 + 打招呼气泡。
5. 两个不同身份触发不同动作与台词；未知身份走 `unknown`。
6. 气泡遵守冷却与每小时上限。
7. 停掉 sidecar 后桌宠继续运行，无报错弹窗。
8. `uv run ruff check apps/deskpet` 与 `uv run --package deskpet pytest` 全绿；仓库内无第三方美术资源。

## 14. 后续版本

| 版本 | 内容 | 依赖本 spec 的接口 |
|---|---|---|
| V2 | 接 LLM 表达（`SpeechSource`）+ 接 Companion 投影与 langTrack 摘要（`ContextProvider`） | 6.3 / 6.4，UI 与状态机不改 |
| V3 | 漫游与物理、TTS、Live2D、多角色切换 | 新增 `MotionDriver`，状态机扩展 |

## 15. 已定决策与风险

已定：D1–D5（见第 4 节）。

| 风险 | 影响 | 缓解 |
|---|---|---|
| PySide6 在 Python 3.13 的可用性 | 阻塞启动 | 实施 Step 0 先验证 `PySide6>=6.8` 安装与透明窗口；不可用则改用 pywebview/Tk 备选 |
| Windows 透明 + 置顶在独占全屏游戏下失效 | 观感 | 明确不支持全屏独占场景，写进 README |
| deepface 识别精度依赖注册照片质量 | 误判导致错误反应 | 去抖 + 置信度阈值 + 未知人兜底；阈值调优属 sidecar 职责 |
| DyberPet 美术授权不明 | 法律 | 资源不进仓、不分发；仅本机个人使用 |
