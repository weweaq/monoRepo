# 下一步做什么 · mono 待办与优先级

> 快照时间：2026-12-27 17:24（Asia/Shanghai）
>
> 这是跨项目的「下一步决策板」，帮你快速选一件事开始做。它不替代各应用的 `docs/ROADMAP.md`、tech 与架构图——真正的执行记录仍按 R5 回写原处；这里只保留优先级、决策和验收标准。
>
> 依据：2026-12-27 的仓库状态、全仓门禁、运行服务、桌面宠物配置与 Companion 运行库只读汇总。数字会变；动手前先看 `git status` 和最近提交。

## 0. 最短答案

**先收口，再开新功能。**

1. **验收并提交工作区里已改好的 12-28 修复：QQ 回复被 memory_maintain 阻塞**（`apps/withlanggraph` 共 7 个文件；测试 2264 passed、ruff 绿，只差提交，约 10 分钟）
2. **把 `feat/deskpet-mvp` 合入 `main`**（已领先 `origin/main` 64 个提交，代码已推送、门禁已绿，别一直吊在 feature 分支）
3. **给 deskpet 的身份音乐填上歌，做一次真机听感验证**（代码已完成，本机配置还是空的）
4. **用 1–2 小时复盘 Companion 的 10 天运行数据，再决定是否继续加功能**

如果今天只做一件：**第 1 件**。想做一个有即时反馈的小任务：**第 3 件**。

## 1. 现状基线（2026-12-27 17:24 快照）

> 注：本节保留 17:24 快照语义；family-board 落地后的变化（6 个 app、dev-console 受管服务 10 条，重启 dev-console 后为 10 张卡）见文末 §7。

| 项目 | 状态 |
|---|---|
| Git（本文提交前） | 分支 `feat/deskpet-mvp` @ `8d0e109`，已跟踪 `origin/feat/deskpet-mvp` 且与远端同点；比 `origin/main`（`6b27754`）多 **38 个提交**；本地 `main` 也还没前进。本文另有 1 个本地 docs 提交、尚未推送 |
| 工作区 | 除 dev-console 的两处未提交改版外干净；那两处未纳入本文提交 |
| 质量门禁 | `ruff check apps packages tests` 通过；全仓 pytest **2372 passed, 4 skipped**（约 3 分钟）；deskpet **53 passed**；mermaid 提示词检查 ALL PASS |
| 服务 | dev-console 在 `http://127.0.0.1:8787/` 运行；它管理的 **9 个服务全部停止**（langtrack / review / gacore / py-wei / py-wei-web / opencode / app-apk / mermaid-viewer / face-console） |
| 开机自启 | 清理收口：失联的 StartupApproved 记录已清、GitHubTrending 旧脚本已删；**没有任何 mono 项目会随开机启动**，dev-console 也要手动开 |
| Companion | 运行数据库停在 **2026-11-08**；10-30 至 11-08 共 10 天数据，计划要求的「两周真实使用观察」没有收口结论 |
| 项目地图 | 仓内 5 个 app：dev-console、withlanggraph、checkself、mermaid-viewer、deskpet；`packages/` 为空；Phase 3 还有 5 个待迁项目 |

## 2. P0 — 先收口（今天）

### P0-1 · 验收并提交 dev-console 仪表盘改版（✅ 已收口：`7effa00` 代码 / `20844c7` 文档）

**现状**：写本文时，工作区只有这两处未提交改动（2026-12-27 22:32 已分两笔提交，工作区已不含这两文件）：

- [apps/dev-console/public/index.html](../apps/dev-console/public/index.html)
- [apps/dev-console/docs/ROADMAP.md](../apps/dev-console/docs/ROADMAP.md)

这是 2026-12-27 的纯前端改版（状态色、卡片、搜索筛选、批量操作、日志/配置弹窗）。ROADMAP 里已有实测记录；本轮没有代它重新验收。dev-console 正在 8787 运行，可以直接打开看。

**下一步**：

- [x] 实际刷新 `http://127.0.0.1:8787/` 看一眼：9 张卡、状态徽标、搜索/筛选、批量按钮、日志/配置弹窗是否符合预期（2026-12-27 复测，见 dev-console 路书）
- [x] 认可后按 R4/R5 分开提交：代码一笔（`7effa00`）、ROADMAP 一笔（`20844c7`）
- [x] 提交后再进入 P0-2（未进入：分支仍未合入 `main`，见 §8）

**完成标准**：真实页面验收通过；代码/文档都提交；工作区干净。

### P0-2 · 把 `feat/deskpet-mvp` 合入 `main`

**现状**：deskpet MVP 及后续修复共 38 个提交已推到 `origin/feat/deskpet-mvp`，但 `origin/main` 还停在 `6b27754`。分支上已完成的功能、测试和文档都不在主线。

**下一步**：

- [ ] 先完成 P0-1，或先 stash 那两处改动，避免带脏工作区切分支
- [ ] 用 GitHub PR 合并，或本地 `main` 快进到 `feat/deskpet-mvp` 后推送
- [ ] 合并后从最新 `main` 开新分支；不要再向已合并的 feature 分支堆新功能

**完成标准**：`origin/main` 包含 `8d0e109` 或其后代；主线门禁绿；后面的新任务从 `main` 开始。

### P0-3 · 给身份音乐填歌并做一次真机听感验证

**现状**：身份音乐代码已在 `8cd94e6` 落地，单元测试覆盖了切歌/停歌。但本机 `apps/deskpet/config/deskpet.json` 里 `music.enabled=true`、`volume=60`、`stop_on_absent=true`，而 gitignored 的 `apps/deskpet/config/reactions.json` 里 `me` 和 `unknown` 都没有 `music` 路径；仓里没有音频文件。**现在启动桌宠听不到任何音乐。**

**下一步**：

- [ ] 准备 1–2 个本地音频，在 gitignored 的 `apps/deskpet/config/reactions.json` 给身份填 `music`（相对路径以该文件目录为基准，也可绝对路径）
- [ ] 留一个身份不配音乐，专门验证「无音乐身份会把上一首停掉」
- [ ] 启动链：dev-console 先启动 face-console（当前停止，模型加载约 30–40 秒），再启动 face_observe sidecar，最后启动桌宠；命令见 [deskpet README](../apps/deskpet/README.md)
- [ ] 听感验收：认出 `me` 起歌 → 换到无音乐身份停歌 → 回来重新起歌 → 沉睡按 `stop_on_absent` 停歌 → 退出不留声

**不要提交**本机的 `reactions.json`、音频文件或任何带姓名的本机配置。暂时不想弄音乐也不影响别的功能，只是当前配置为空所以没有声音。

**完成标准**：至少一次真人/模拟身份切换的真机听感验证；把时间和结果写回 [deskpet 路书](../apps/deskpet/docs/ROADMAP.md)。

## 3. P1 — 选一条主线（本周）

### P1-A · Companion：先用真实数据决定去留

**现状**：Companion 的自我记忆、关系/Mood、日记、活动、生活心跳、统一意图卡在 10-30 至 10-31 集中落地，之后只有 11-03 的测试修复。运行库 `apps/withlanggraph/data/companion.db` 最后写到 **2026-11-08 08:55**，共 10 天，没有两周验收结论文档。

只读汇总（2026-12-27）：

- `proactive.message.sent`：**29** 条
- `companion_outreach_feedback`：**23** 条，系统分类 `positive` 16 / `no_response` 7
- `companion_activity`：51 条，完成 46 / 失败 5
- `companion_intent`：24 条，**全部是 `act` 且全部 `done`**；没有 `watch` / `promise`
- `companion_commitment`：2 条，**都停在 `proposed`**
- `companion_journal`：18 条 final（private 9 / to_owner 9）；`companion_reflection`：21 条 active
- `companion_mood`、`companion_self_preference`：表为空

这些只是线索，不是结论：`positive` 是自动分类，不等于真人满意度；空表也不一定是坏，可能是没触发。

**下一步**（1–2 小时）：

- [ ] 人工回看 29 条主动消息与回复：哪些有用、哪些重复/打扰/不像本人；记下 3 个具体例子
- [ ] 查两个数据疑点：为什么 2 条承诺一直 `proposed`？`watch`/`promise` 为什么没有落库记录？是入口没走到，还是没接线？
- [ ] 按原 V2 观察门槛判定「通过 / 不通过 / 数据不足需要再跑几天」；只有 10 天，不要直接当两周验收
- [ ] 写下结论：继续哪一个功能、暂停哪一块、是否关掉 heartbeat/journal 对应调度

**完成标准**：在 [withlanggraph 路书](../apps/withlanggraph/docs/ROADMAP.md) 追加一条写清楚结论的记录；如果结论是暂停，停掉相关调度，避免下次启动服务后自动发消息。

**为什么排这么前**：Companion 是投入最大的方向；在不知道它是否真的让人愿意回复之前，新加 V4 功能很可能是在未验证的底座上加复杂度。

### P1-B · deskpet：把它变成日常真的好用的工具

优先做短、能看到反馈的两件：

- [ ] **接入 dev-console 受管服务**：当前 9 个受管服务里没有 deskpet，也没有 face_observe sidecar。给两者加服务定义/本地覆盖，做到能一键启停、看日志（做完身份音乐后再做）
- [ ] **真人唤醒摸底一次**：摄像头黑帧曾挡住「真人出现 → 唤醒」，只做过真机桩+登记照识别。现在摄像头打开后验一次 `/observe`；如果仍黑帧，记录环境阻塞并放回待办，不继续钻

再之后（见 P2）才是 LLM 台词/Companion 上下文、多显示器、打包。

**完成标准**：仪表盘可以启动/停止桌宠相关进程；真人链路有「通过/仍被黑帧挡住」的明确结论。

### P1-C · 修门禁脚本漏带 vector extra

**现状**：[tools/scripts/check.ps1](../tools/scripts/check.ps1) 同步时只带 `--extra qq`，而 [withlanggraph 的踩坑 16](../apps/withlanggraph/AGENTS.md) 明确要求 `--extra vector --extra qq` 一起给；否则 `uv sync` 会把 vector 依赖当多余项 prune 掉，可能出现「测试绿、运行时向量检索静默降级」。

**下一步**：

- [x] 把 `check.ps1` 的 sync 行补成 `uv sync --all-packages --extra qq --extra vector`（2026-12-27 完成，提交 `6587855`）
- [x] 在停掉使用这些依赖的服务后验证：`uv pip check`、`import huggingface_hub, sentence_transformers`（2026-12-27 实测 `extras ok`；`uv pip check` 仅剩 1 条存量不兼容 `rapidocr-onnxruntime` 需 Python < 3.13，非本次引入）
- [x] 跑一次完整门禁（2026-12-27 晚随 family-board 落地全仓复跑：ruff 全绿，pytest 2403 passed / 4 skipped，详见 family-board 路书）

**完成标准**：一键门禁脚本与仓规一致；跑完不会剪掉 vector/qq extras。这个改动很小、收益高，适合插空做。

### P1-D · 决定两份「运行时数据」怎么处置

**现状**：`.gitignore` 已忽略 `data/`，但 [device_aliases.json](../apps/withlanggraph/data/device_aliases.json) 与 [location_coord_systems.json](../apps/withlanggraph/data/location_coord_systems.json) 已被跟踪，仍属真实运行时数据（设备 UUID / 坐标制式时段）。见 [11-07 体检报告](./dailyCheck/2026-11-07.md)。

**下一步**：

- [ ] 二选一并写进 ADR 或路书：**当人工策展配置保留**，还是**从当前索引移除、只留本机 ignored 文件**
- [ ] 若移除：先备份，再 `git rm --cached`（不是删本机文件）
- [ ] 是否需要清理历史交给另一次决定；不要现在贸然改写历史

**完成标准**：仓库不再「规则说 data/ 不入库、实际却跟踪两份真实数据」的模糊状态。

### P1-E · 只在你决定继续 Companion 后：清三条审计遗留

10-31 P1 审计已登记、仓库里没看到后续关闭记录：

- [ ] permission token 持久化与审批
- [ ] 预算前置拦截
- [ ] TrustedContext 接线

先完成 P1-A；如果结论是暂停 Companion，不要现在投入。若要继续，每一项单独小步、补回归测试，并回写路书/tech/架构图。

## 4. P2 — 以后再做 / 现在别开

| 任务 | 何时值得做 / 备注 |
|---|---|
| deskpet V2：`SpeechSource` 接 LLM、`ContextProvider` 接 Companion/langTrack | P1-A 结论为继续、且 P0 全部收口后再开 |
| deskpet 多显示器/缩放复测、独立打包 | 先用起来；主屏稳定后再说 |
| 11-07 体检的三条小尾巴：`test_face_observe` 默认值缺 3 条断言、`test_presence_event_is_frozen` 名不副实、README 未提 presence hold | ✅ 2026-12-27 已修（`ced41eb` / `733bcaf`）；顺手修，不影响主线 |
| `withlanggraph` lint 债 362 处、`checkself` lint 债 106 处、ruff 升级、混合换行 | 存量债，除非要改对应模块，不做专项 |
| `amap-sdk`、`ga-logging` 等共享包提炼 | 暂缓；触发条件未到，别预防性抽象 |
| Phase 3 迁入 generic-agent / claw1 / claw0 / py-wei / my-test-crew | 先给这 5 个做「还需要吗」的 go/no-go；没在用的项目宁可直接归档，不为迁完而迁 |
| monorepo 质量基建：CI、commit-msg hook、依赖审计 | 主线稳定后；别同时开很多战线 |
| ZCode 里的「每日仓库体检（每天 9:00）」自动任务 | 仍 enabled，但最后运行停在 10-28、下次预定 10-29，ZCode 现在也没在跑；若不再用就停用/删除，要恢复就先启动 ZCode 确认调度 |
| mermaid-viewer 的 HTTP 测试、旧评论迁移、dev-console 启停实测 | 需要架构图评审时再捡；不是当前瓶颈 |

## 5. 建议的节奏

- **今天（约 1 小时）**：P0-1 → P0-2 → 如果还有精力，填歌做 P0-3 的听感验证
- **下一次深度工作（约 2 小时）**：只做 P1-A，产出 Companion 观察期结论
- **之后视结论二选一**：
  - 继续 Companion → 先修 P1-E 的三项审计遗留，再做新能力
  - 回到 deskpet → P1-B 接 dev-console、验真人唤醒
- **任何时候 15 分钟空隙**：P1-C 的门禁 extra 修复、11-07 的三条小尾巴

**复盘提醒**：完成任何一项后，勾掉这里并把结论写回对应应用的路书；一周后再回看，不要让这份文档变成第二份过时路书。

## 6. 来源索引

- 仓级：[AGENTS.md](../AGENTS.md)、[项目地图 README](../README.md)、[monorepo 指导](./monorepo-guide.md)
- 应用：[deskpet 路书](../apps/deskpet/docs/ROADMAP.md)、[deskpet README](../apps/deskpet/README.md)、[deskpet tech](../apps/deskpet/docs/deskpet-tech.md)、[family-board 路书](../apps/family-board/docs/ROADMAP.md)、[withlanggraph 路书](../apps/withlanggraph/docs/ROADMAP.md)、[dev-console 路书](../apps/dev-console/docs/ROADMAP.md)、[checkself 路书](../apps/checkself/docs/ROADMAP.md)、[mermaid-viewer 路书](../apps/mermaid-viewer/docs/ROADMAP.md)
- 设计稿：[Companion V2 计划](./companion-self-memory-v2-plan.md)、[Companion 生命周期](./companion-lifecycle.md)、[主动询问 4.0](../apps/withlanggraph/docs/proactive-inquiry-4.0-design.md)
- 体检：[2026-11-07 报告](./dailyCheck/2026-11-07.md)

## 7. 2026-12-27 晚 · 本次收口更新

- **P1-C 已完成**：`tools/scripts/check.ps1` sync 补 `--extra vector`（`6587855`），`uv sync --all-packages --extra qq --extra vector` 后实测 `huggingface_hub` / `sentence_transformers` 导入正常；结论已回写 [withlanggraph 路书](../apps/withlanggraph/docs/ROADMAP.md)。
- **P2 的 11-07 体检三条小尾巴已完成**：`test_face_observe.py` 补 3 条默认值断言、`test_presence_event_is_frozen` 补 `FrozenInstanceError` 断言、README/tech 补 presence hold 说明（`ced41eb` / `733bcaf`），已回写 [deskpet 路书](../apps/deskpet/docs/ROADMAP.md)。
- **新增仓内 app `family-board`**（家庭共用看板：成员待办 + 冰箱食材保质期，stdlib only，端口 8130）：设计稿经独立 agent 从用户视角审视 8 条阻塞问题修订并复审 PASS，已落地 DB/HTTP/前端/测试/文档并接入 dev-console 受管服务（`apps/dev-console/services.json` 新增 `family-board` 条目）；详见 [family-board 路书](../apps/family-board/docs/ROADMAP.md)。仓内 app 增至 6 个；dev-console 受管服务 9 → 10 条，重启 dev-console 后仪表盘为 10 张卡（本次未重启用户运行中的 dev-console；`apps/dev-console/docs/ROADMAP.md` 含未提交 WIP，其本次变更记录暂缓补记）。
- **未改动**：P0-1（dev-console 未提交 WIP 仍原样保留在工作区，未混入本次提交）、P0-2、P0-3、P1-A、P1-B、P1-D、P1-E 按原判断留给人工决策/执行。

## 8. 2026-12-29 晚 · 工作区盘点与进度更新

**分支**：`feat/deskpet-mvp` @ `20844c7`，与 `origin/feat/deskpet-mvp` 同点；`origin/main` 仍停在旧点，本分支领先 **64** 个提交（P0-2 未做）。`main` 本地比 `origin/main` ahead 2。

**工作区未提交：7 个文件，全部属于 12-28 的「QQ 回复被 memory_maintain 同步阻塞（134 s）」修复**，无别的活：

| 类别 | 文件 |
|---|---|
| 代码 | `apps/withlanggraph/src/gacore/graph.py`、`src/gacore/memory_audit.py` |
| 测试 | `apps/withlanggraph/tests/conftest.py`、`tests/test_memory_maintenance.py` |
| 文档 | `apps/withlanggraph/docs/ROADMAP.md`、`docs/langTrack-tech.md`、`docs/architecture-flow.mmd` |

- 内容：`memory_maintain` 改为 daemon 线程后台派发（节点立即 `return {}`，不再卡回复发送）；`_maintenance_text` 剥离 `[本条消息真实时间 ...]` 首行；`memory_audit` `by_action` 嵌套计数 + 兜底 `except Exception`；conftest 全局 stub 向量库/judge、隔离 qq 配置、用例结束排空后台线程。
- 2026-12-29 18:40 复验：`uv run pytest apps/withlanggraph/tests -q` → **2264 passed, 1 warning**（115.39 s）；`ruff check` 上述 4 个 py 文件 → All checks passed。
- 待办：这 7 个文件只差一笔提交（建议按 R4/R5 拆代码 + 文档）——**18:45 已按 R4/R5 拆三笔提交**：`46d9d28` fix(代码+测试)、`d355228` docs(withlanggraph)、`14224a0` docs(repo)；工作区已干净。
- **测试残留已清（18:47，用户确认后）**：`memory/qq_chat_log.jsonl` 删 `user-1`/`admin-1` 行 2320 条（余 542 条，全是本人的）；`data/qq_known_users.json`、`data/proactive_state.json`、`data/qq_user_threads.json` 删同名键。备份在 `%TEMP%\qq_cleanup_backup_20261229\`。
- **未动**：P0-2、P0-3、P1-A、P1-B、P1-D、P1-E。
