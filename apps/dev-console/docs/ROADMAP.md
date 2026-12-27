# dev-console 路线图与执行记录

> 本文件记录 dev-console 的开发进度与每次改动的执行日志。
> 格式约定（根规则 R5）：每次代码改动后追加一条记录，包含「背景 / 已完成 / 实测验证 / 偏差说明 / 待办更新」五段。

## 项目背景

本地开发服务控制台：单文件 Python（stdlib only）HTTP 服务 + 原生 JS 仪表盘，用于在本机启停/检视 `services.json` 中定义的自家开发服务。仅绑 loopback，变更接口需 token。

## 待办

- [x] Phase 0 → Phase 1 迁移：迁入 mono 仓库，接入 uv workspace
- [x] 卡片勾选 + 批量启动/重启/停止仅作用于所选
- [ ] 补基础测试（进程探测的纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径，用环境变量或相对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

---

## 执行记录

### 2026-09-04 — 迁入 mono 仓库 (Phase 1)

**背景**：mono 仓库 Phase 0 骨架搭建完成，按路线图 Phase 1 迁入最轻量的 dev-console 作为试点。

**已完成**：
- 通过 `git subtree add` 将 dev-console 完整历史（9 条提交）迁入 `apps/dev-console/`
- 新增 `pyproject.toml`，接入 uv workspace（零第三方依赖）
- 包级入口脚本 `dev-console` 指向 `server:main`

**实测验证**：
- `uv sync` 成功，workspace 正确识别 dev-console 成员（26 packages resolved）
- 单实例守卫：8787 被原实例占用时按设计退出，错误落盘 `logs/startup-error.log` + `app.jsonl`
- 临时改绑 8788 冒烟：`/api/status` 200（6 服务，运行检测与原实例一致）、`/` 200、无 token POST `/api/stop` 正确返回 401
- 迁移忠实性：新旧仓库 `public/index.html` git blob 哈希一致（3227aecc），工作区差异仅为 CRLF/LF 换行表示
- 冒烟后已还原端口为 8787 并清理测试日志

**偏差说明**：
- 原 AGENTS.md 为 PROJECT KNOWLEDGE BASE 格式，迁移后按 R8 规则调整为包级约定格式，代码地图与反模式条目保留
- `services.json` 中的绝对路径（cwd/interpreter 指向旧目录 WithLangGraph/py-wei 等）暂未模板化，待后续统一处理

**待办更新**：
- [x] 启动冒烟测试（2026-09-04 完成）
- [x] ruff + pytest 全绿（2026-09-04 完成）
- [ ] services.json 模板化（去本机绝对路径）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-09-09 — 启动器路径切到 mono + 管理台切换

**背景**：dev-console 迁入 mono 后，start.bat/start-console.vbs 仍指向旧独立目录
`D:\AAAmyPrj\github\myrepos\dev-console`；且实际运行中的管理台也是从旧目录启动、
内存缓存旧 services.json，导致通过它启动的 langTrack/gacore 跑回原仓库代码。

**已完成**：
- start.bat / start-console.vbs 的 cwd 与 pythonw 解释器路径改为
  `mono\apps\dev-console` + `mono\.venv\Scripts\pythonw.exe`
- 停旧管理台（旧目录），从 mono/apps/dev-console 重启，mono 的 services.json 生效
- langTrack/gacore 已通过 mono 管理台正常启动

**实测验证**：新管理台 `/api/config` 返回 langtrack/gacore 的 interpreter/cwd
均指向 mono；两个服务进程 cmdline 确认用 mono 解释器与代码。

**偏差说明**：
- 管理台的 CONFIG 在进程启动时加载一次，改 services.json 后必须重启管理台才生效
- 旧独立目录 `D:\AAAmyPrj\github\myrepos\dev-console` 仍在（独立 git 仓库），
  是否废弃待定；其启动器已不推荐使用

**待办更新**：上文「services.json 模板化」应一并覆盖 start.bat/start-console.vbs
的硬编码路径，或改用环境变量注入。

### 2026-09-12 — 服务卡片加「打开前端」直达按钮

**背景**：多个受管服务带浏览器页面（WeiTrack 看板、APK 分发页、mmd 查看器、opencode web），但卡片只展示端口，没有直达入口。用户希望每个有前端的服务能一键新开网页；buildApp skill 此前也未声明"前端接入"字段。

**已完成**：
- `server.py::_serve_status`：每个服务返回新增 `frontend` 字段（透传 `services.json` 的 `frontend`，无则空串），接口不影响其他元数据
- `public/index.html`：卡片 actions 区新增「打开」按钮（绿色、定宽），仅当服务声明 `frontend` 才显示；运行中且非 busy 时可点，点击 `window.open(s.frontend, "_blank")` 新开网页；未运行置灰
- `services.json`：给 4 个有浏览器界面的服务补 `frontend` 完整 loopback URL（py-wei-web→5555/、opencode→4096/、app-apk→8080/、mermaid-viewer→8123/apps/mermaid-viewer/viewer.html）；langtrack（纯上报 API）/gacore/py-wei 无页面不填
- `.trae/skills/buildApp/SKILL.md`：B 部分服务字段表新增 `frontend` 行；坑清单新增第 6 条（frontend 与端口手绑 + 后台服务防弹窗、建议 pythonw）

**实测验证**：
- `services.json` JSON 解析合法，`frontend` 共 4 条且值与端口对应
- `uv run ruff check apps/dev-console` 通过
- 重启 dev-console 后 `/api/status` 返回各服务 `frontend` 字段正确；（「打开」按钮的实际点选由仪表盘人工验证）

**偏差说明**：
- `frontend` 为完整绝对 URL，偏静态，刻意**不进配置面板可编辑集**（`EDITABLE_FIELDS` 不含它），只由 `services.json` 模板声明；改端口需手动同步 frontend，已写入 buildApp skill 坑清单
- dev-console 为单文件微服务，无独立 tech/architecture-flow 文档（由 AGENTS.md 代码地图承载），本次只同步 ROADMAP/AGENTS 心智模型未失真

**待办更新**：
- [x] 服务卡片「打开」按钮 + frontend 字段（2026-09-12）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-09-29 — langtrack 补 frontend：其 dashboard 已有可开页面

**背景**：2026-09-12 那条记录当时写「langtrack（纯上报 API）无页面不填」——彼时确无页面。此后 langtrack 演进出了 Web 仪表盘（`gacore/langTrack/dashboard.py` + `server.py` 的 `GET /dashboard` 路由），「打开」按钮对 langtrack 变得有意义：一点即开 `http://127.0.0.1:8000/dashboard` 查看每日 app 采集质量（来源覆盖卡）。

**已完成**：
- `services.json`：langtrack 服务补 `"frontend": "http://127.0.0.1:8000/dashboard"`（位于 `notes` 之后，与其余服务格式一致）
- 运行机制零改动：`server.py::_serve_status` 本就透传 `frontend`，`public/index.html` 本就按 `frontend` + running 显示可点的「打开」按钮——只差数据

**实测验证**：
- `services.json` JSON 解析合法（用 `json.load` 校验通过）
- 重启 dev-console（`start.bat`，杀旧 `server.py` PID 25184 → 启新实例）后 `GET /api/status`（注意**不带 `?token` query**，否则 `self.path` 变成 `/api/status?...` 匹配 404）返回 `langtrack.frontend = http://127.0.0.1:8000/dashboard`、`running=True`，`ports_open` 健康
- 前端逻辑（index.html line 248-253）确认：有 `frontend` 且非 busy 且 running 时「打开」按钮显示可点

**偏差说明**：
- 沿用既有约定：`frontend` 不进配置面板可编辑集（`EDITABLE_FIELDS` 不含），仅 `services.json` 模板声明；端口改动需手动同步
- gacore（无 HTTP 端口，仅命令行特征判定存活）/py-wei（`--no-dashboard` 纯采集）仍**不填** frontend，合理

**待办更新**：
- [x] langtrack 服务「打开」按钮直达数据看板（2026-09-29）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-10-05 — 服务卡片勾选：批量启停只作用于所选

**背景**：顶部「全部启动/全部停止」原先遍历全部受管服务（8 个），一次误触即全仓启停。
用户希望优化为勾选卡片、批量按钮只影响勾选的服务。

**已完成**（仅 `public/index.html`，后端零改动——批量本就是前端循环调单服务接口）：
- 每张卡片 `.top` 行最前新增复选框（`.pick`，`data-id` 绑服务 id），勾选卡片加 `.sel`
  高亮（accent 边框 + 底色微调）
- 新增 `selected: Set<string>` 保存勾选，跨 5s 轮询重渲染保持（render 重建时按 Set 恢复
  checkbox 与高亮）；服务下线时 `updateBatchBar` 清理残留 id
- header 批量按钮联动：勾选数 n>0 时文案变「启动所选 (n)/停止所选 (n)」并可用；
  n=0 时回「全部启动/全部停止」并置灰（title 提示先勾选），杜绝无差别全量启停
- 新增「全选/清空所选」切换按钮；busy 期间批量按钮与复选框全部禁用
- `batch()` 目标列表改为 `selectedServices()`；批量停止确认框列出所选服务数与名称
- hint 补充勾选语义说明

**实测验证**（浏览器实机走查 8787 在跑实例，前端零构建刷新即生效）：
- 初始：8 卡各带复选框、批量按钮置灰
- 勾 1/2 张：按钮变「启动所选 (1)/(2)」可用，卡片高亮正确
- 全选 → 8 张全勾「启动所选 (8)」，再点清空 → 全部还原
- 勾选跨 6.5s（>1 个轮询周期）保持不丢
- 点「停止所选」弹出 confirm 拦截（已取消，未发请求）
- `uv run ruff check apps/dev-console` 通过；全仓 pytest 1305 passed
  （3 failed 均在 withlanggraph，为该包并行在途改动所致，与本改动无关）

**偏差说明**：
- 纯前端交互改动，不涉及接口/表/数据流，AGENTS.md 代码地图无需变更
- 批量完成后刻意**保留**勾选（便于部分失败后重试），非一次性动作语义

**待办更新**：
- [x] 卡片勾选 + 批量启停仅作用于所选（2026-10-05）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-10-28 — 新增「重启所选」批量按钮

**背景**：批量启停只作用于勾选卡片后，改完代码的常见动作是「勾选几个 → 全部重启」，
但顶部只有启动/停止，只能逐张卡片点「重启」，或退化成先停止再启动两轮。

**已完成**（前端 `public/index.html` + 后端 `server.py` 一处正确性修正）：
- header 在「启动」与「停止」之间新增 `restartAll` 按钮，`batch("/api/restart", "批量重启")`
- `updateBatchBar()` 接管第三个按钮：勾选数 n>0 → 「重启所选 (n)」可用；n=0 → 「全部重启」置灰
  （title 提示先勾选）；busy 期间与其余批量按钮、复选框一同禁用
- `batch()` 对 `/api/restart` 追加确认框（列出所选数量与名称），文案点明「已停止的会直接被拉起」
  ——与批量停止同级破坏性，防误触
- hint 同步为「启动/重启/停止」仅作用于所选
- **后端修正**：`restart_service()` 原先无论 stop 结果如何都只看 start——stop 杀不动进程时
  `start_service()` 会撞单实例守卫返回 `ok=True, "已在运行 (pid X)"`，于是「重启」报成功但代码根本没重载。
  现新增模块常量 `_STOP_PARTIAL`（`stop_service()` 的「停止未完成」前缀同源引用），
  `restart_service()` 在其命中**且 start 同时报成功**时返回 `ok=False`，消息追加
  「（停止阶段有残留进程，重启可能未生效）」；单卡「重启」同样受益

**实测验证**（浏览器实机走查 8787 在跑实例，前端零构建刷新即生效）：
- 初始：`#restartAll` 存在，文案「全部重启」，disabled=true
- 勾选 2 张卡：三个批量按钮同步变「启动/重启/停止所选 (2)」并可用，卡片高亮 2 张
- 点「重启所选」：confirm 文案为「确定重启所选 2 个服务？（强制结束进程后重新启动，已停止的会直接被拉起）」
  且列出真实服务名；确认框取消时 `postAction` 调用 0 次（未发请求）
- 取消勾选后按钮回落「全部重启」并置灰
- header 在 1000px 宽下无溢出（`scrollWidth == clientWidth`）
- `restart_service()` 四分支 monkeypatch 实测（临时脚本，未入库）：无进程可停+start 成功 → ok=True；
  正常 stop+start → ok=True；stop 残留+start 报「已在运行」→ ok=False 且消息含「重启可能未生效」；
  start 失败 → ok=False
- 刻意未在实机触发真实重启：会杀掉正在运行的服务，交由用户自行点验

**遗留（未在本步处理，按需另开小步）**：
- `_kill_pids_force()` 只按「stdout 里没有存活 PID」判成功，不看 `returncode`；若 PowerShell
  整段脚本没跑起来（被拦截/解析失败），空 stdout 会被当成「全杀成功」。属既有缺陷，
  `_STOP_PARTIAL` 覆盖不到；收紧需实测 `Stop-Process -ErrorAction SilentlyContinue` 的退出码行为，
  贸然加 `returncode != 0 → 视为全存活` 有误报风险，故本次不动
- 「已停止的服务点重启」提示语仍是 `✓ 没有可停止的进程：…；started (pid X)`，功能正确但读着像失败
- 批量串行无中断：单服务重启约 3–4s，勾 8 个约 30s，期间全 UI 禁用

**偏差说明**：
- 前端为纯交互改动，不涉及接口/表/数据流；后端仅改变 `restart_service()` 的成败判定，
  路由与请求/响应结构不变（仍 `{ok, message}`）
- 语义沿用单卡「重启」：对已停止的服务点重启 = 直接拉起（`stop_service` 容忍 not running）
- 与批量停止一致：完成后保留勾选，便于部分失败重试

**待办更新**：
- [x] 顶部新增「重启所选」（2026-10-28）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-10-31 — 纳管 Face Console（DeepFace 人脸管理台）

**背景**：`GenericAgent/face_console` 是本机 DeepFace 人脸管理台（摄像头实时识别 + 人脸库增删 +
注册/重建，端口 7861），此前只能手动裸跑，进程/端口/启停没有统一入口。用户要求接入
dev-console 变成受管服务。

**已完成**：
- `services.json` 新增 `face-console` 条目：`ports:[7861]`、`cwd=GenericAgent`、
  `interpreter=D:\softwares\miniconda\pythonw.exe`（必须 base conda，`envs\deepface` 缺
  fastapi/psycopg）、`args=[face_console\app.py]`、`match=["face_console\\app.py"]`、
  `frontend=http://127.0.0.1:7861/`、notes 说明模型加载约 30–40 s
- face_console 侧配套：`app.py` 新增 `load_local_env()`（启动时读 `face_console/.env` 或
  `GenericAgent/.env` 补齐缺失环境变量）；新增 `face_console/.env`（gitignored，放
  `DEEPFACE_POSTGRES_URI`）与 `start-console.vbs`（双击零窗口裸启动备用）
- **顺带修 `start.bat` 的误杀**：原杀进程过滤 `CommandLine -match 'server\.py'` 会把
  `viewer_server.py`（mermaid-viewer）一起杀掉；改为 `(?:^|\s)server\.py\s*$`
- 未改 `server.py`（stdlib-only 与接口均不动）

**实测验证**：
- `services.json` JSON 解析通过，9 个服务；重启 dev-console 后 `/api/status` 出现 `face-console`
- `POST /api/start {"service":"face-console"}` → `started (pid 34512)`；7861 监听、
  `/api/status` ready（`detector=yunet`，模型加载约 35 s）、`GET /` 200（35 738 bytes）
- `POST /api/restart {"service":"face-console"}` → `stopped 1 process(es)；started (pid 32912)`，
  重启后再次 ready，状态 `running=true / ports_open=[7861]`
- 服务日志落 `logs/2026-10-31-232426/services/face-console.log`，含 uvicorn 访问日志与 TF 初始化输出
- 存量 6 个服务在 dev-console 重启后仍 `running=true`；被误杀的 mermaid-viewer 已用
  `/api/start` 恢复（该误杀由旧过滤规则复现，已随上条修复）
- 进程命令行反查：新过滤规则命中 dev-console 的 2 个 server.py 进程，不命中
  `gacore.review_server` / `viewer_server.py`

**偏差说明**：
- `DEEPFACE_POSTGRES_URI` **不写进 services.json**（R9 密钥不落地），由 `face_console/.env`
  在应用启动时加载；`services.local.json` 未改动
- `services.json` 模板化（去本机绝对路径）待办仍未处理，本条沿用现状写法
- dev-console 的 config 仍是启动时加载一次：以后改 services.json 仍需重启管理台才生效

**待办更新**：
- [x] face-console 纳入 dev-console 受管（2026-10-31）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）

### 2026-12-27 — 仪表盘展示改版（纯前端 `public/index.html`，两轮评审修订）

**背景**：`http://127.0.0.1:8787/` 旧版卡片 300px 五列偏挤，服务名在括号处乱换行、按钮行因「打开」按钮有无而不对齐；
已停止状态用红点（9 个服务像 9 个故障）；顶部提示条长期占位；操作按钮 6 个平铺无主次。用户要求优化展示；
改版后按用户视角评审意见再改一版。

**已完成**（仅改 `public/index.html`，后端/接口/配置零改动；刷新即生效，无需重启控制台）：
- 视觉体系：冷灰蓝底 + 薄荷绿单一强调色 + 语义色（运行绿 / 端口未就绪琥珀 / 停止中性灰 / 危险红），
  本地字体栈 Bahnschrift + Segoe UI Variable + Cascadia Mono（不联网拉字体）；`--faint` 提亮到 `#7f8ea3` 以过 AA 对比度，
  副标题/状态/端口字号小幅上调
- 布局：最大宽度 1440px，桌面 3 列 × 3 行（9 卡无孤儿行），≤1080px 两列、≤700px 单列；卡片等高、按钮行底部对齐
- 卡片信息结构：服务名拆为主标题 + 括号内副标题（mono）；状态徽标区分 运行中 / 端口未就绪 / 已停止；
  端口 chip 按 已监听/未监听/未启动 着色 + PID chip；备注来自 `GET /api/config` 的 `notes`（2 行截断，点击展开全文）
- 状态感知操作：已停止卡只保留「启动」+「日志/配置」；运行/异常卡只保留「打开（若有 frontend）/重启/停止」；
  异常卡「打开」禁用并提示未监听端口；避免运行中点启动的假成功、停止态点停止的误导报错
- 概览与筛选合一：去掉与筛选重复的指标卡，改为 全部 / 运行中 / 端口未就绪 / 已停止 四个计数筛选（共 4 个互斥状态，
  运行中不再吞掉端口未就绪；计数随搜索范围联动，非零运行/异常用绿/琥珀强调）；搜索（id/名称/端口/备注，`/` 聚焦、Esc 清空、
  带 × 清除按钮）、全选（仅当前视图，已选满时变「取消全选」）、手动刷新、骨架屏/空结果/连接失败重试
- 批量操作安全性：批量条默认隐藏，仅在有勾选时以吸顶条出现；批量启停只作用于**当前视图内**的已选项，
  被筛选/搜索隐藏的已选项显式标出（「另有 N 项不在当前视图，不参与批量操作」），可一键「清空所选」；原批量确认框保留
- 日志弹窗：WARN 琥珀 / ERROR·Traceback 红着色（按行建 DOM 节点，纯 textContent 无 XSS）、复制按钮、
  上翻自动暂停跟随并显示「↓ 已暂停跟随，点击回到底部」；保留 2s 轮询与 ANSI 清洗
- 配置弹窗：env 文本域 6 行（`#cfgEnv` 最小高 136px）；按服务状态显示「保存并重启 / 保存并启动」；
  有未保存修改时关闭（按钮/遮罩/Esc）需确认；保存/重置失败保留弹窗与编辑内容；接口/401 错误有 toast/banner
- 细节与可访问性：toast 失败 7s、可点击收起；顶栏地址改为点击复制；同步时间显示到分钟，断连显示「连接中断 · 上次 HH:MM」；
  首次连接失败只保留列表空态（不再叠加 banner），中途断连显示 banner + 上次同步时间并淡化卡片区；
  自定义复选框带服务名 aria-label、skip-link 目标 `tabindex="-1"`、弹窗打开聚焦关闭按钮并在关闭后还原焦点、
  focus-visible、`prefers-reduced-motion`、提示条折叠进页脚 `<details>`
- 两轮评审：第一轮代码/回归检视 PASS（附非阻断建议），第二轮用户视角评审 7/10（P1：隐藏已选项误操作风险、批量条常驻占屏、
  指标重复且吞掉异常、按钮不随状态收敛；P2：3×3 布局、对比度、备注展开、日志/配置弹窗、toast/搜索/断连提示等），
  第二版均已按意见修订

**实测验证**：
- `node --check` 提取的内联脚本语法通过；`uv run ruff check apps packages tests` 全绿；`uv run pytest tests -q` 2 passed
- 本机 8787 实机截图（headless Chrome 1920×912）：9 卡 3×3 等高、一屏内完整展示、无横向溢出
- 临时 mock 服务（临时文件未入库）覆盖 运行中 3 / 端口未就绪 1 / 已停止 5 的混合状态，1920×912 / 1280×860 / 534×900
  截图检查通过（含选中吸顶条、日志/配置弹窗）；DOM 断言通过：
  批量条初始隐藏、勾选后显示、筛选后隐藏已选项不参与且按钮禁用、清空后隐藏；全选 9 → 筛选运行中后仅操作 3 且提示另有 6 项；
  搜索 3 张且计数联动为 3、清除恢复 9；空结果计数 0；动作按钮按状态收敛（停止卡只有启动，运行卡无启动，异常卡打开禁用）；
  筛选 异常=1 / 运行中=3 / 已停止=5；日志 ANSI 已清洗、WARN 着色、复制按钮存在；配置弹窗字段回填、
  env 6 行、停止态「保存并启动」/运行态「保存并重启」、脏字段关闭弹确认且取消可留；启动 toast `✓ started (pid 99999)`；
  全程 `window.onerror` 为空
- 三档视口 `scrollWidth <= innerWidth`（534/1280/1920），列数分别为 1/3/3，无横向滚动

**偏差说明**：
- 纯前端展示层改动，未触碰 `server.py`、`services.json` 与任何 API 契约；备注通过已有的公开 `GET /api/config` 叠加，
  该接口不可用时卡片只留空备注位，不影响启停/日志/配置
- 批量操作条改为仅有勾选时出现，原「全部启动/全部重启/全部停止」语义彻底移除；无勾选时不再显示按钮，
  有勾选时文案为「X 所选 (n)」且仅作用于当前视图中的已选项
- 状态筛选从三类改为四类互斥：运行中（端口就绪）/ 端口未就绪 / 已停止；顶部统计卡被移除，计数并入筛选按钮
- 卡片操作按钮按状态显隐（而非仅禁用）；已停止卡不再显示「打开」，运行/异常卡不再显示「启动」（后端接口能力未变）
- 配置弹窗空 env 仍显示 6 行高文本域（保持布局稳定，不会截断内容）；保存失败不再自动关闭弹窗（旧版会关闭）
- 顶栏地址与日志复制使用 `navigator.clipboard`，非安全上下文时回退 `execCommand("copy")`
- dev-console 无独立 tech/architecture-flow 文档（由包级 AGENTS.md 代码地图承载）；本次无接口/数据流变化，代码地图不失真

**待办更新**：
- [x] 仪表盘展示改版（2026-12-27，含用户视角评审第二版）
- [ ] 补基础测试（进程探测纯函数部分）
- [ ] services.json 模板化（去掉本机绝对路径）
- [ ] Windows 服务化（nssm 或 Task Scheduler 常驻）
