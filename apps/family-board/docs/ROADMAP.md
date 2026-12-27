# ROADMAP — family-board 执行记录与进度

## 待办清单

- [x] 设计稿经独立 agent 从用户视角审视（8 条阻塞问题修订后复审 PASS，2026-12-27）
- [x] MVP 落地：DB 内核 + 到期纯函数、HTTP 服务 + JSONL 日志、移动优先前端、测试、R5 三处文档
- [x] 接入 dev-console 受管服务（`services.json`，端口 8130，需重启 dev-console 生效）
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
