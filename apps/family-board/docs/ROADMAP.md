# ROADMAP — family-board 执行记录与进度

## 待办清单

- [x] 设计稿经独立 agent 从用户视角审视（8 条阻塞问题修订后复审 PASS，2026-12-27）
- [x] MVP 落地：DB 内核 + 到期纯函数、HTTP 服务 + JSONL 日志、移动优先前端、测试、R5 三处文档
- [x] 接入 dev-console 受管服务（`services.json`，端口 8130，需重启 dev-console 生效）
- [x] 小度语音摘要固化（`family_board.voice` → 官方 MCP `xiaodu_speak`，2026-12-27）
- [x] 页面小度语音入口：预填摘要、可改文字、≤500 字校验、发送反馈（2026-12-27）
- [ ] 每日/早晚定时调用小度语音摘要（时间待用户决定；本批未创建定时任务）
- [ ] 可选：轮询 `xiaodu_list_device_history` 采集语音交互文本（只读，非实时流；待用户决定是否做）
- [ ] 真机手机（同局域网 WiFi）实测打开与读写（浏览器自动化已过 375px，真机待验）
- [ ] 出门前「复制清单成文字」（v1 非目标；解决在外购物时局域网打不开的问题）
- [ ] 后续可选：重复任务、首页/标签页过期提醒、成员头像、二维码地址卡片
- [ ] 成员名/条目在另一设备修改时，打开中的成员管理弹窗不自动刷新（当前只保护输入不丢失）

## 执行记录

### 2026-12-27 · MVP 落地（设计 → 用户视角审视 → 实现 → 浏览器冒烟）

**背景**：需要一个家庭内网共用的轻量看板，记录多个成员的待办（冰箱食材快坏、个人/家庭任务等）。用户要求家庭内部使用、可不考虑隐私安全；流程上先写设计稿并派另一个 agent 从用户视角审视，通过后再实现；同时结合 `docs/next-steps.md` 中属实且有价值的小项一起做。

**已完成**：

- 设计：`docs/superpowers/specs/2026-12-27-family-board-design.md`（`6ce7a65`）。首轮用户视角审视判 NEEDS_CHANGE（出门场景与仅局域网矛盾、身份/筛选混乱、手机三列难用、冰箱入口深且只靠颜色、轮询打断输入、删除成员后果不清、首开门槛、验收缺流程），按 8 条阻塞问题修订为 v2（单页不切 tab + 吸顶冰箱摘要、砍 `doing` 与成员筛选 pills 改「只看我的」+「我是谁/换人」、手机单列、颜色+文字、弹窗输入保护、跳过建成员与删除确认文案、补齐验收）后复审 **PASS**；4 条 nice-to-have（添加按钮、摘要口径不含今天、换人自动关筛选、场景 A 措辞）也一并纳入。实施计划 `docs/superpowers/plans/2026-12-27-family-board.md`（`7e6efdd`）。
- `edac22b`：新增 `apps/family-board` 成员（`name="family-board"`，stdlib only，`src/family_board`，入口 `family_board.server:main`）；`domain.py` 纯函数 `expiry_info` / `fridge_summary` / `due_info` / `parse_iso_date`；`db.py` SQLite `_migrate_v1`（`PRAGMA user_version=1`）+ `members` / `items` 两表（含 `created_at` / `updated_at` 东八默认）、成员自动配色、条目 CRUD、完成人与完成时间、删除成员置空引用并返回未分配数、清空已完成、输入校验；测试 21 条。
- `feee9ca`：`logger.py` `JsonlLogger`（`logs/<runstamp>/app.jsonl` + stdout、敏感字段掩码、线程锁）；`server.py` `FamilyBoardServer` / `Handler` / `build_state` / `make_server` / `main`（默认 `0.0.0.0:8130`，同源静态前端；`/api/health`、`/api/state`、成员与条目 CRUD、`DELETE /api/items/done`；400/404/409/500 映射；写请求先读完 body 防 keep-alive 残字节）；测试累计 29 条。
- `9fe0eef`：`public/index.html` / `style.css` / `app.js` 原生零依赖单页（温暖奶油纸底 + 柿子橙/鼠尾草绿/芥末黄语义色）：吸顶摘要（已过期/今天到期/1–3 天后到期（不含今天）+ 待办数）、待办快捷添加与详细表单、只看我的筛选条、已完成折叠/重新打开/清空确认、冰箱到期 chips 与颜色+文字紧急度、用掉了/扔掉了分开确认、成员管理与我是谁/换人、删除成员确认写明未分配后果、弹窗与快捷输入不被轮询覆盖、离线人话横幅+重试；测试累计 30 条。
- `724f235`：修正 `.btn` 覆盖 `.desktop-only` 的样式优先级（375px 下手机不再露出桌面刷新/成员按钮）。
- `7de30ff`：`JsonlLogger` 对 stdout 强制 `reconfigure(encoding="utf-8")`，修复重定向到文件/管道时 Windows 默认 GBK 导致 JSONL 中文乱码；补单测，测试累计 31 条。
- `3f63abc`：`apps/dev-console/services.json` 新增 `family-board` 条目（端口 8130 唯一、`match=["family_board","--port 8130"]`、`cwd=apps/family-board`、`pythonw.exe -m family_board --host 0.0.0.0 --port 8130`、`frontend=http://127.0.0.1:8130/`）。
- 文档：本文件、`family-board-tech.md`、`architecture-flow.mmd`、`README.md`、`AGENTS.md`、`data/README.md`；根 `README.md` 项目地图 / 根 `AGENTS.md` 状态行同步；`docs/next-steps.md` 勾掉 P1-C 与 deskpet 三条小尾巴并追加本次收口更新。

**实测验证**：

- `uv run --no-sync pytest apps/family-board/tests -q` → **31 passed**（1.62s）
- `uv run --no-sync ruff check apps/family-board` → All checks passed!
- 浏览器冒烟（Playwright Chromium headless，脚本在临时目录不入库）→ **41 项断言全过**，覆盖 desktop 1280×900 与 mobile 375×812：成员新增、「我是谁」、待办快捷/编辑/完成/完成人/清空确认、只看我的、冰箱 3 天后 chip/过期前置/摘要口径/用掉了/扔掉了确认、弹窗与快捷输入在后台刷新下保留、删除成员确认文案与条目回退「全家」、断网人话横幅与重连、375px 无横向溢出与冰箱区前置、更多菜单与触控目标 ≥ 40px、无控制台错误（刻意 abort 的一次离线请求除外）。
- 真实 dev-console 解释器命令验证：`.venv\Scripts\pythonw.exe -m family_board --host 127.0.0.1 --port 8130 --db <tmp> --log-dir <tmp>` → `/api/health` 200、`/` 200、stdout 输出 UTF-8 JSONL 启动日志、`logs/<runstamp>/app.jsonl` 落盘。
- `tools/scripts/check.ps1` 补 `--extra vector` 后 `uv sync --all-packages --extra qq --extra vector` 成功，`import huggingface_hub, sentence_transformers` 通过；deskpet 补断言/文档后 `apps/deskpet/tests` **53 passed**、ruff 通过。
- 全仓门禁：`uv run --no-sync ruff check apps packages tests` → All checks passed!；`uv run --no-sync pytest -q` → **2403 passed, 4 skipped, 3 warnings**（327.99s，3 条 warning 均为存量 starlette/fastapi deprecation）。

**偏差说明**：

- 手机端 `< 900px` 把冰箱区排在待办区之前（`order: -1`），以便「打开首页就能看到冰箱区和快捷添加」；桌面端仍为待办/已完成左右两栏 + 冰箱卡片网格并排。
- `GET /api/state` 在 `{today, members, items}` 基础上额外返回 `summary`，并给 fridge 条目附 `expiry`、task 条目附 `due`；`POST/PATCH /api/items` 返回的 item 也附对应字段。口径仍由 `domain.py` 单一真源计算，避免前端重复实现日期算术。
- 名称/条目删除的确认文案按对象区分（用掉了 / 扔掉了 / 删除待办 / 清空已完成 / 删除成员），文案不写泛化的「确定/取消」。
- `services.json` 变更需重启 dev-console 才会在仪表盘出现 `family-board`；本次未重启用户正在运行的 dev-console，只以相同解释器/参数手工验证启动与访问。

**待办更新**：新增「真机手机实测」「复制清单成文字」「重复任务/提醒等后续可选」「成员管理弹窗跨端刷新」；`docs/next-steps.md` 的 P1-C 与 deskpet 三条小尾巴已关闭；P0-1/P0-2/P0-3/P1-A/P1-B/P1-D/P1-E 维持原判留给人工。

### 2026-12-27 · 检视闭环修复（5 路并行检视 → 修复 → 复审）

**背景**：按根 AGENTS.md「开发-检视闭环」派 5 个 general 子 agent 并行分区检视 `eb94350..HEAD`：目标验证 PASS（10 条验收标准与 8 条用户视角阻塞项逐条落代码）、QA PASS、上下文挖掘 PASS、代码质量 FAIL（2 条阻塞）、安全 FAIL（1 条阻塞）。

**已完成**：

- **安全阻塞 · keep-alive body 协议失同步**：`server.py` 新增 `_prepare_body` / `_discard_body`——所有请求（含 GET 带 body）在派发前读完 body；`Content-Length` 非法/为负或 `Transfer-Encoding` 非 `identity`（如 chunked）回 `400` 并 `Connection: close`；`> 64KiB` 时 ≤ 1MiB 先 drain 再回 `400`、否则直接回 `400`，同样带 `Connection: close`；`Handler.timeout = 30`。`tests/test_server.py` 新增 raw socket 回归：超大 body 只剩单个 400 + 关闭、非法 Content-Length 关闭、chunked 400+关闭、GET 带 body 保持连接对齐。
- **代码质量阻塞 · 触控目标**：`.summary-fridge` `min-height` 36px → 40px，与「触控目标 ≥ 40px」契约一致（浏览器实测高度 41.7px）。
- **代码质量阻塞 · 迁移版本号**：`_migrate_v1` 固定写 `PRAGMA user_version = 1`（不再用 `SCHEMA_VERSION`），`_ensure_schema` 逐级判断；包级 AGENTS 与 tech 同步说明每个 `_migrate_vN` 只写自己的版本号。
- **其他真实小缺陷**：`_parse_id` 改为仅 ASCII 十进制（`²` 等上标字符返回 404 而非 500，补 raw socket 测例）；清空已完成按钮 `finally` 按当前已完成数重置禁用态；顶栏桌面按钮（刷新/成员管理）断点从 700px 统一到 900px（与布局一致，新增 800px 浏览器断言）；写操作成功日志记录真实状态码 200/201（补断言）；`main` 仅在 `--host 0.0.0.0` 时打印局域网地址（与 mermaid-viewer 一致）；未选「我是谁」首次成功操作 toast 轻提示可点顶部选择；已完成卡片始终显示负责人徽标（空为「全家」）；删除死代码 `now_cst_text`，`today_cst` 测试改为对比东八日期；`sqlite3.connect(timeout=10.0)`；根 `.gitignore` 改为 `apps/*/data/*` + `!apps/*/data/README.md`（各 data README 可自然入库）；架构图 `LOG` 节点移入 `logger.py` 子图；`docs/next-steps.md` 补 §1 快照注记、family-board 链接与 `uv pip check` 存量说明。
- **新增测试**：`test_db.py` 补未知 `actor_id` 完成报错、删除成员未分配仅计 `assignee_id`；`test_server.py` 补部分 PATCH/重名/400/404、raw socket keep-alive 用例、上标 id 404、日志状态码。
- **复审后收口（nice-to-have）**：`_prepare_body` 严格解析 `Content-Length`（至多一个、非空 ASCII 纯十进制，拒绝 `+5`/重复头/空值），任何 `Transfer-Encoding`（含 `identity`）一律 `400` + `Connection: close`；`_ensure_schema` 改由 `_MIGRATIONS` 映射 + `SCHEMA_VERSION` 逐级驱动（每个 `_migrate_vN` 仍只写自己的 `PRAGMA user_version = N`）；tech 补 `Handler.timeout = 30`、`setOnline(true)` 口径（任何 HTTP 响应即视为可达）、`_prepare_body` 与 `_MIGRATIONS` 说明；`test_db` 修正 `SCHEMA_VERSION` 断言归属；`test_server` 补重复/畸形 `Content-Length`、`Transfer-Encoding: identity` 与 `> 1MiB` 直接 400 用例；合计 **40 条**。
- **检视提及但未做（不阻塞，记入后续）**：写接口 `Content-Type` 校验、SQLite WAL、前端自动化测试入库、成员管理弹窗跨端刷新。

**实测验证**：

- `uv run --no-sync pytest apps/family-board/tests -q` → **40 passed**（2.33s）；`uv run --no-sync ruff check apps/family-board` → All checks passed!
- 浏览器冒烟（Playwright Chromium headless）→ **44 项断言全过**（较上轮 +3：摘要按钮高度 ≥ 40px、800px 仍用手机顶栏、清空已完成按钮禁用态）。
- 全仓门禁：`uv run --no-sync ruff check apps packages tests` → All checks passed!；`uv run --no-sync pytest -q` → **2412 passed, 4 skipped, 3 warnings**（159.87s，3 条 warning 均为存量 starlette/fastapi deprecation）。

**偏差说明**：无 HTTP 成功响应契约变更；新增的 400+`Connection: close` 仅作用于畸形/超限/不支持的请求体。架构图仅移动 `LOG` 节点到 `logger.py` 子图，节点与连线语义不变。`apps/dev-console/docs/ROADMAP.md` 因含他人未提交 WIP 仍未补记本次 services.json 变更，待 P0-1 收口后补一条。

**复审结论**：安全与代码质量两位原检视 agent 复核均为 `<verdict>PASS</verdict>`、无阻塞问题；3 条阻塞问题确认关闭。

**待办更新**：检视闭环完成（检视 → 修复 → 复审 PASS）；上一节待办不变。

### 2026-12-27 · 小度语音摘要固化（官方智能终端 MCP）

**背景**：用户实测小度语音播报可用，要求固化后续使用。此前同一轮为找常亮屏替代，用官方 MCP 对在线的小度智能屏 Mini（XD-SDD04-2401，设备名“管家”）测过：`xiaodu_open_web_page`（局域网 + 公网 URL）、`push_resource_to_xiaodu`（图片/本地 MP4）、带链接设备通知在这台机器上都没有画面；`xiaodu_speak` 实测可完整播报 491 字，766 字被拒（“文本长度超限，请输入长度500字符以内的文本”）。因此只固化语音，不把屏幕展示写成已支持。

**已完成**：

- 新增 `src/family_board/voice.py`：`build_voice_summary` 从 `build_state` 结果生成 ≤500 字符摘要（食材过期/今天到期/1–3 天内，待办逾期/今天截止/1–3 天内；同档按距今天数、食材先于待办、id 排序）；只列紧急项标题，无日期/远期/已完成不列标题，只计总数；超预算从尾部删项并报“另有 N 项未播报，请打开家庭看板查看”
- `select_online_device` 选唯一在线设备（多台需 `--device` 名称）；`speak_text` 先校验 ≤500 字，再经 `mcporter call xiaodu.xiaodu_speak` 播报；**以返回文本含 `文本发送成功` 为成功**（超限时官方仍可能 `isError=false`，只在文本里报错）
- CLI：`python -m family_board.voice --dry-run`（只打印）/ 默认从 SQLite 生成并播报 / `--text "..."` / `--device 名称` / `--db`；`pyproject.toml` 增 `family-board-voice` 入口（下次 sync 后生成）。token 只在仓库外 mcporter 配置；不新增 Python 依赖、不新增 DB 表、不自动建定时任务
- `tests/test_voice.py` 9 例：空看板、紧急项文案与排序、排除已完成/远期/无日期标题、500 字硬上限与省略提示、设备选择、成功判据、超长先行拒绝、CLI dry-run
- 三处文档同步：README（用法与边界）、`family-board-tech.md`（§1/§2/§3.1/§9/§10）、`architecture-flow.mmd`（新增 Voice 子图、`build_voice_summary`/`speak_text`/`main` 节点与 `mcporter→xiaodu_speak` 外部节点）；AGENTS 的 2.5 与代码地图同步。小图按 codemap 自检三档：节点/连线均能回溯源码（外部节点标注 mcporter），无 UNVERIFIED

**实测验证**：

- `uv run --no-sync --package family-board pytest apps/family-board/tests -q` → **49 passed**（2.15s）
- `uv run --no-sync ruff check apps packages tests` → All checks passed!；`git diff --check` 通过
- 全仓 `uv run --no-sync --all-packages pytest -q` → **2421 passed, 4 skipped, 3 warnings**（120.46s）
- `python -m family_board.voice --dry-run`（当前空库）→ `家庭看板，12月27日。目前没有待办，冰箱里也没有记录。`
- `python -m family_board.voice --text "家庭看板语音播报已接通，以后可以按摘要播报今天的事项。"` → CLI 打印“小度语音播报已发送（27 字）”，MCP 返回 `文本发送成功`；同一 `xiaodu_speak` 的 491 字长播报已由用户确认从第 1 段听到第 10 段

**反向能力结论（未固化代码）**：官方 `xiaodu_list_device_history` 可只读查询最近 50 条交互的 query/reply（按 `trigger=voice` 过滤用户语音），适合轮询“刚刚说了什么”，不是实时音频流。尝试 `xiaodu_record_audio`（15s）时任务失败 `rtc_get_media_failed (exit_code 252)`，且用户收到一通小度来电；**已停止调用，不封装进本模块**，并把“不要调用 record_audio”写进 README/AGENTS/tech。

**偏差说明**：需要互联网与百度 OAuth 授权（用本机 mcporter 配置），不是局域网离线功能；摘要文本会经百度云端。`family-board-voice` 入口需下次 sync 后生效，当前用 `python -m family_board.voice` 即可；未动 dev-console 的用户未提交 WIP。

**待办更新**：顶部新增已完成的语音固化一条、待用户决定的定时播报和可选历史轮询两条；其余待办不变。

### 2026-12-27 · 页面小度语音入口（摘要预填 + 自定义文字）

**背景**：用户希望“在页面上触发一下就能发语音，也能自定义文字”。原有 `voice` CLI + 官方 MCP 已可用，需要加页面入口和 HTTP API，并复用同一套摘要/发送逻辑。

**已完成**：

- `server.py`：`GET /api/voice/summary` 返回 `{"text","chars","max_chars":500}`（用 `build_state` + `voice.build_voice_summary`）；`POST /api/voice/speak` 收 `{"text"}`，strip 后校验非空且 ≤500，`_VOICE_SPEAK_LOCK` 串行调 `voice.speak_text`，成功 `{"ok":true,"chars":N}`；空/超长 `400`；`VoiceError` 写 WARNING 并回 `502 {"error"}`（不泄露 token）
- 前端 `index.html`：桌面顶栏 `voiceBtn` + 手机「更多」菜单 `voiceBtnMobile`；`app.js`：`openVoiceModal` 先调 summary 预填 textarea，可编辑；用 `Array.from(...).length` 按码点显示 `n / 500 字`，空/超限禁发；发送中禁用输入与按钮防重复；该请求 60s 超时；成功后 `closeModal` + toast「已发送到小度（N 字）」，失败保留输入并 toast；`api` 增加可选 `timeoutMs`（既有无参调用不变）；`style.css` 增加 `.voice-count` / `.over`
- 测试：`test_server.py` 新增 5 例（summary 预填、speak 去空白单次调用、空/501 字 400 且不调 MCP、VoiceError→502、页面含 `voiceBtn`/`voiceBtnMobile`/`openVoiceModal`）
- 文档同步：README 页面入口/接口/无鉴权边界、AGENTS 2.2/2.5/代码地图、tech §3.1/§4/§9/§10、architecture-flow 加前端→`/api/voice/*` 与 H→voice 的连线；按 codemap 自检节点/连线有源码对应

**实测验证**：

- `uv run --no-sync --package family-board pytest apps/family-board/tests -q` → **54 passed**（2.66s）；全仓 `uv run --no-sync --all-packages pytest -q` → **2426 passed, 4 skipped, 3 warnings**（117.71s）；ruff、`node --check public/app.js`、`git diff --check` 通过
- 原 family-board 进程仍加载旧代码（dev-console 也没加载 family-board，仍是 9 服务），按原命令手动重启 family-board（PID 14452/19932 → 12164/31900）；重启后 `GET /api/voice/summary` 200，返回 66 字当前摘要（含“牛奶还有3天到期”）
- 独立 Edge 窗口实测：点「小度语音」→ 弹窗自动预填 66/500 字 → 改成自定义 24 字「页面语音测试成功，家庭看板可以发送自定义播报了。」→ 点发送显示「发送中…」→ 弹窗关闭并 toast「已发送到小度（24 字）」；服务日志 `POST /api/voice/speak {"status":200}`；小度历史出现对应 `xiaodu_speak`（已下发）。另见一次 22:17:29 的摘要发送日志/历史（页面触发），未改动 dev-console 的未提交 WIP

**偏差说明**：页面无鉴权，同一局域网能打开页面的人都能触发播报（已写入 README）；发送依赖本机 `mcporter` 与已授权 token、互联网，浏览器请求须等待服务端调 MCP 完成（实测约数秒，≥1.8s、≤6.8s）；失败恢复路径仅做代码走查，未做真实网络故障注入。dev-console 尚未加载 family-board，要显示受管卡片仍需重启 dev-console（未动其 WIP）

**待办更新**：顶部新增已完成的页面入口一条；其余不变。
