# ROADMAP — deskpet 执行记录与进度

## 待办清单

- [ ] 感知 sidecar（deepface 识别 + `/observe` 服务）落地，替换 `perception.kind=null`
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
