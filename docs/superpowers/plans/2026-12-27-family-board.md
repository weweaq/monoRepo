# family-board 家庭共用看板 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 mono 仓新增 stdlib-only 的家庭共用看板 app（成员待办 + 冰箱食材保质期），手机/电脑同局域网使用，并接入 dev-console 受管服务。

**Architecture:** Python 标准库 `http.server` + `sqlite3` 提供同源 JSON API 与静态前端；前端原生 HTML/CSS/JS 单页（首页常驻冰箱摘要 + 待办区 + 冰箱区）；到期紧急度由 Python 纯函数计算后随 `/api/state` 一起返回，前端只负责展示。

**Tech Stack:** Python 3.12+（stdlib only）、SQLite、pytest、ruff、原生 HTML/CSS/JS（零依赖零构建）。

**Spec:** `docs/superpowers/specs/2026-12-27-family-board-design.md`

## Global Constraints

- 服务端 stdlib only，`dependencies = []`，不引第三方库；前端不用 CDN/外链字体。
- 无鉴权；默认绑 `0.0.0.0:8130`；`--host` / `--port` / `--db` 可覆盖。
- 每张表必须有 `created_at` / `updated_at`，默认 `datetime('now','+8 hours')`；迁移走 `_migrate_*` + `PRAGMA user_version`。
- 数据库默认 `apps/family-board/data/family_board.db`（gitignored）；日志 `apps/family-board/logs/<runstamp>/app.jsonl`（gitignored）。
- 状态只有 `todo` / `done`（无 `doing`）；`assignee_id` 为空表示「全家」。
- 冰箱紧急度同时有颜色与文字：已过期 N 天 / 今天到期 / 还有 N 天（1–3 天为临期）/ 无日期；摘要口径「已过期 X · 今天到期 Y · 1–3 天后到期 Z（不含今天）」。
- 删除条目/用掉了/清空已完成/删除成员都要确认；删除成员确认写明「名下 N 个条目将变为未分配（全家），历史完成人不再显示」。
- 弹窗打开期间后台轮询刷新不得重绘、关闭弹窗或覆盖输入。
- commit 中文、`type(scope): 描述`，小步提交；不 `git push`；不触碰他人未提交的 `apps/dev-console/docs/ROADMAP.md` 与 `apps/dev-console/public/index.html`。
- 门禁：`uv run ruff check apps packages tests` 与 `uv run --all-packages pytest apps/family-board/tests` 全绿。

## Review Focus

- 空数据库首次访问：`/api/state` 返回 `{today, members: [], items: []}`，页面无报错且可直接添加任务/冰箱条目（不强制建成员）。
- 冰箱到期日边界：昨天/今天/3 天后/4 天后/无日期分别得到 已过期 1 天 / 今天到期 / 还有 3 天（临期）/ 还有 4 天（正常）/ 无日期；摘要不重复计算今天。
- 成员被删除后：其负责人/创建人/完成人字段置空，条目保留并显示「全家」，接口返回 `unassigned` 计数。
- 服务未启动/连接失败：前端显示人话横幅 + 重试按钮，不显示原始报错；轮询恢复后自动消失。
- 恶意/异常输入：非法 JSON、非法日期、非法 kind/status、超长/空白标题、不存在的 id、重名成员分别返回 400/404/409，不 500。

---

### Task 1: 包骨架 + DB 内核 + 到期紧急度纯函数

**Files:**
- Create: `apps/family-board/pyproject.toml`、`apps/family-board/.gitignore`、`apps/family-board/src/family_board/__init__.py`、`src/family_board/domain.py`、`src/family_board/db.py`
- Test: `apps/family-board/tests/test_expiry.py`、`apps/family-board/tests/test_db.py`

**Interfaces:**
- Produces: `domain.expiry_info(expires_on: str | None, today: str) -> dict`（keys: `state`, `label`, `days`）；`domain.fridge_summary(items: list[dict], today: str) -> dict`（`expired`, `today`, `soon`, `total`）；`domain.due_info(due_date, today)`。
- Produces: `db.connect(db_path) -> sqlite3.Connection`（启用外键 + 迁移）、`db.init_db(db_path)`、`db.today_cst() -> str`、`db.now_cst_text() -> str`；CRUD：`list_members/create_member/update_member/delete_member`、`list_items/create_item/update_item/delete_item/clear_done`、`get_state(db_path) -> dict`；异常 `ValidationError/NotFoundError/ConflictError`。
- `connect` 每次调用执行 `_migrate_v1`（`PRAGMA user_version` 0→1，幂等）。

**Steps:**
- [ ] 写 `test_expiry.py`（边界：昨天/今天/3天后/4天后/None/非法日期）与 `test_db.py`（迁移幂等、表含时间列、成员唯一与自动配色、条目 CRUD、成员删除置空 + unassigned 计数、清空已完成只删已完成 task、非法输入报错）。
- [ ] 跑 `uv run pytest apps/family-board/tests -q` 确认失败（模块不存在）。
- [ ] 实现 `pyproject.toml`（name=`family-board`、scripts=`family-board = "family_board.server:main"`、src 布局）、`.gitignore`、`domain.py`、`db.py`。
- [ ] 跑 `uv sync --all-packages` 与 `uv run --no-sync pytest apps/family-board/tests -q` 确认全过。
- [ ] Commit: `feat(family-board): 新增 db 内核与到期紧急度纯函数`。

### Task 2: HTTP 服务 + JSONL 日志 + 端到端测试

**Files:**
- Create: `src/family_board/logger.py`、`src/family_board/server.py`、`src/family_board/__main__.py`
- Test: `apps/family-board/tests/test_server.py`

**Interfaces:**
- Produces: `server.make_server(db_path: str, host: str = "127.0.0.1", port: int = 8130, logger=None) -> FamilyBoardServer`（ThreadingHTTPServer，属性 `db_path`）；`server.main(argv=None) -> None`。
- 路由（JSON）：`GET /`、`/app.js`、`/style.css`、`/api/health`、`/api/state`；`POST /api/members`、`POST /api/items`；`PATCH/DELETE /api/members/<id>`、`PATCH/DELETE /api/items/<id>`；`DELETE /api/items/done`。
- `GET /api/state` 的 items 为 fridge 附带 `expiry`（`expiry_info` 结果）、为 task 附带 `due`（`due_info` 结果），并返回东八区 `today`。
- 错误映射：`ValidationError→400`、`NotFoundError→404`、`ConflictError→409`、其他→500 `{"error":"服务器内部错误"}`；响应统一 `Cache-Control: no-store`。
- `logger.JsonlLogger`：`log(level, module, message, context=None, error_type=None, stack_trace=None)` 输出 JSONL 到 `logs/<runstamp>/app.jsonl` 并同步写 stdout，带线程锁。

**Steps:**
- [ ] 写 `test_server.py`：起临时端口服务 + urllib 覆盖 health/state、成员/条目 CRUD、状态完成记录 `completed_at/completed_by` 与改回清空、`DELETE /api/items/done`、非法 JSON/日期/kind/超长标题 400、不存在 id 404、重名 409、静态首页 200、fridge expiry 字段。
- [ ] 跑测试确认失败。
- [ ] 实现 `logger.py`、`server.py`、`__main__.py`（argparse `--host` 默认 `0.0.0.0`、`--port` 8130、`--db` 默认 app data 下 `family_board.db`；启动日志含本机/局域网 URL）。
- [ ] 跑测试与 `uv run ruff check apps/family-board` 确认通过。
- [ ] Commit: `feat(family-board): 新增 HTTP 服务与 JSONL 日志`。

### Task 3: 移动优先前端看板

**Files:**
- Create: `apps/family-board/public/index.html`、`public/style.css`、`public/app.js`

**Interfaces:**
- 消费 `GET /api/state`、成员/条目 CRUD、`DELETE /api/items/done`；`localStorage` 键 `fb_me` 保存当前操作人 id，`fb_me_name` 可省略（从 state 解析）。
- 静态 DOM 骨架 + 仅更新动态容器（列表/摘要），快捷输入框不随轮询重绘；编辑弹窗独立 DOM，轮询不触碰。

**Steps:**
- [ ] 写 HTML 骨架：顶栏（标题、我是谁 chip、更多/刷新）、吸顶摘要条、待办区（快捷添加 + 只看我的 + 待办列表 + 已完成折叠）、冰箱区（快捷添加 + 到期 chips + 自定义日期 + 列表）、弹窗根。
- [ ] 写 CSS：温暖家庭感（奶油纸底 + 柿子橙/鼠尾草绿/芥末黄语义色）、移动优先单列、≥900px 两栏布局、触控目标 ≥40px、focus-visible、prefers-reduced-motion。
- [ ] 写 JS：渲染、轮询 10s + visibilitychange、连接失败人话横幅、创建/编辑/删除/完成/清空/用掉了/成员管理与确认框、只看我的开关（换人自动关闭并轻提示）、modal 不被轮询重绘、toast、防重复提交。
- [ ] 验证：`node --check apps/family-board/public/app.js`；启动服务用浏览器/HTTP 冒烟验证关键路径；ruff 不受影响。
- [ ] Commit: `feat(family-board): 新增移动优先前端看板页面`。

### Task 4: 应用文档（R5 三处 + README/AGENTS/数据说明）

**Files:**
- Create: `apps/family-board/README.md`、`AGENTS.md`、`data/README.md`、`docs/ROADMAP.md`、`docs/family-board-tech.md`、`docs/architecture-flow.mmd`
- Modify: `README.md`（项目地图补 family-board 一行）
- 文档需与实现符号一致（模块/函数/表/接口/行号不需要，但符号名一致）；架构图每个 class 样式 ID 必须有对应节点。

**Steps:**
- [ ] 写 ROADMAP（背景/已完成/实测验证/偏差说明/待办更新）、tech（架构、数据流、表结构、API、前端、测试）、architecture-flow.mmd、README、AGENTS、data/README。
- [ ] 更新根 README 项目地图。
- [ ] 校验架构图 class ID 无悬空、tech 中符号与源码一致。
- [ ] Commit: `docs(family-board): 新增应用文档（ROADMAP/tech/架构图/README）` 与 `docs(repo): README 项目地图补 family-board`。

### Task 5: 接入 dev-console 受管服务 + 实测验收

**Files:**
- Modify: `apps/dev-console/services.json`

**Steps:**
- [ ] 加 `family-board` 条目：`interpreter` `.venv\Scripts\pythonw.exe`、`args ["-m","family_board","--host","0.0.0.0","--port","8130"]`、`cwd` `apps\family-board`、`ports [8130]`、`match ["family_board","--port 8130"]`、`frontend http://127.0.0.1:8130/`、`notes`。
- [ ] 用与条目相同的命令手工启动 `pythonw.exe -m family_board ...` 验证 HTTP 可达（`/api/health`、`/`），然后结束进程；确认未与其它服务端口冲突。
- [ ] Commit: `feat(dev-console): 接入 family-board 受管服务`。
- [ ] 全仓门禁 `uv run ruff check apps packages tests` + `uv run --all-packages pytest apps/family-board/tests -q`；派 general 子 agent 检视本次改动并修复 blocking 问题。
