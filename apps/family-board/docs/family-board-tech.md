# family-board 技术文档

家庭共用看板：多成员待办 + 冰箱食材保质期。服务端 Python 标准库（`http.server` + `sqlite3`），前端原生 HTML/CSS/JS 零构建，无外链。默认绑定 `0.0.0.0:8130` 供家庭局域网访问，无鉴权。

- 应用级架构图（单一真源）：[`./architecture-flow.mmd`](./architecture-flow.mmd)
- 包级约定：[`../AGENTS.md`](../AGENTS.md)
- 设计稿/实施计划：`docs/superpowers/specs/2026-12-27-family-board-design.md`、`docs/superpowers/plans/2026-12-27-family-board.md`

## 1. 架构总览

四层，全部同进程/同源：

| 层 | 位置 | 说明 |
|---|---|---|
| 前端单页 | `public/index.html` / `style.css` / `app.js` | 原生 JS；静态 DOM 骨架 + 动态渲染列表/摘要；弹窗 DOM 独立于轮询重绘 |
| HTTP 服务 | `src/family_board/server.py` | `FamilyBoardServer`（`ThreadingHTTPServer`）+ `Handler`；同源托管静态资源与 `/api/*` |
| 领域纯函数 | `src/family_board/domain.py` | `expiry_info` / `fridge_summary` / `due_info` / `parse_iso_date`，无 I/O |
| 存储 | `src/family_board/db.py` → `data/family_board.db` | SQLite 两表 `members` / `items`，`PRAGMA user_version=1`；每请求独立连接 |
| 可选语音摘要 | `src/family_board/voice.py` | 直接读 SQLite → ≤500 字摘要 → `mcporter` → 小度官方 MCP `xiaodu_speak`（需互联网 + 用户目录授权，token 不落仓库） |

日志：`src/family_board/logger.py` 的 `JsonlLogger`。

## 2. 模块与符号（代码地图）

| 符号 | 位置 | 作用 |
|---|---|---|
| `parse_iso_date` | `domain.py` | 严格校验 `YYYY-MM-DD` 并返回 `date` |
| `expiry_info(expires_on, today)` | `domain.py` | 返回 `{"state","label","days"}`，state ∈ `expired / today / soon / ok / none` |
| `fridge_summary(items, today)` | `domain.py` | 统计 `{"expired","today","soon","total"}`，仅 `kind == "fridge"`，`soon` 不含今天 |
| `due_info(due_date, today)` | `domain.py` | 返回 `{"state","label","days"}`，state ∈ `overdue / today / upcoming / none` |
| `connect` / `init_db` / `_ensure_schema` / `_migrate_v1` / `_MIGRATIONS` | `db.py` | 连接（开启外键、`timeout=10s`）、建表迁移（`_migrate_v1` 写 `PRAGMA user_version = 1`，`_ensure_schema` 按 `_MIGRATIONS` 映射从当前版本逐级升级到 `SCHEMA_VERSION`） |
| `today_cst` | `db.py` | 东八区日期 `YYYY-MM-DD`（`Asia/Shanghai`，无 tzdata 回退固定 +08:00） |
| `list_members` / `create_member` / `update_member` / `delete_member` | `db.py` | 成员 CRUD、自动配色（`PALETTE`）、重名 `ConflictError`、删除时关联字段置空并返回未分配条目数 |
| `list_items` / `create_item` / `update_item` / `delete_item` / `clear_done` | `db.py` | 条目 CRUD、完成/重开记录、清空已完成（仅 `kind='task' AND status='done'`） |
| `get_state` | `db.py` | `{"today","members","items"}` 原始状态 |
| `ValidationError` / `NotFoundError` / `ConflictError` | `db.py` | 映射 HTTP 400 / 404 / 409 |
| `JsonlLogger.log` | `logger.py` | 写 `logs/<runstamp>/app.jsonl` 并同步写 stdout；敏感键掩码 |
| `_enrich_item` / `build_state` | `server.py` | 给 fridge 附 `expiry`、task 附 `due`；`build_state` 另附 `summary` |
| `build_voice_summary` / `_candidates` / `_counts_sentence` | `voice.py` | 从 `build_state` 结果生成 ≤500 字符摘要：只列过期/临期食材与逾期/临近截止的未完成待办，按紧急度排序；超预算丢尾部并报未播报数量 |
| `select_online_device` / `speak_text` / `_call_mcporter` | `voice.py` | 选在线设备（多台需 `--device`），校验 ≤500 字后调用 `mcporter call xiaodu.xiaodu_speak`；只有返回文本含 `文本发送成功` 才算成功 |
| `FamilyBoardServer` / `Handler` | `server.py` | 服务实例持有 `db_path`、`logger`；`Handler.timeout = 30` 空闲超时；`Handler._dispatch` 统一路由、错误映射、按真实状态码写日志；`_prepare_body` 预读/限制请求体，无法安全消费时回 400 + `Connection: close`；`_parse_id` 仅接受 ASCII 十进制数字 |
| `make_server(db_path, host, port, logger)` | `server.py` | 初始化 DB 并返回 `FamilyBoardServer`（`port=0` 可用于测试） |
| `main(argv)` | `server.py` | CLI：`--host`（默认 `0.0.0.0`）、`--port`（默认 `8130`）、`--db`（默认 `data/family_board.db`）、`--log-dir` |
| `loadState` / `doLoad` / `applyState` / `render` | `app.js` | 串行化状态刷新链；只重绘列表/摘要/徽标 |
| `mutate` / `api` | `app.js` | 写请求 `pendingOps` 计数；8s 超时；网络失败/非 2xx 转人话错误与离线横幅 |
| `askConfirm` / `toast` | `app.js` | 自定义确认弹窗（返回 Promise）与轻提示 |

## 3. 数据流

```mermaid
sequenceDiagram
    actor U as 家庭成员(手机/电脑)
    participant F as public/app.js
    participant H as server.py Handler
    participant D as db.py
    participant P as domain.py
    participant L as JsonlLogger
    participant DB as data/family_board.db

    rect rgba(225,235,255,0.35)
    Note over U,DB: 首屏与轮询（每 10s / 回到页面）
    U->>F: 打开 http://<ip>:8130/
    F->>H: GET /app.js /style.css
    H-->>F: 静态资源（Handler._serve_static）
    F->>H: GET /api/state
    H->>D: get_state
    D->>DB: SELECT members / items
    DB-->>D: rows
    D-->>H: today, members, items
    H->>P: expiry_info / due_info / fridge_summary
    P-->>H: expiry / due / summary
    H-->>F: {today, members, items, summary}
    F-->>U: render() 重绘列表与摘要（不触碰快捷输入/弹窗）
    end

    rect rgba(235,245,225,0.35)
    Note over U,DB: 写操作（POST/PATCH/DELETE）
    U->>F: 添加/编辑/完成/用掉了/删除/成员管理
    F->>H: JSON 请求（mutate 计数 pendingOps）
    H->>D: create_item / update_item / delete_member ...
    D->>DB: INSERT / UPDATE / DELETE（单事务）
    DB-->>D: row / rowcount
    D-->>H: dict / 计数
    H->>L: INFO 记录（方法 + 路径；错误写 WARNING/ERROR）
    L-->>L: 追加 app.jsonl + stdout UTF-8
    H-->>F: 200/201 或 {error} 400/404/409/500
    F->>H: 串行 GET /api/state 拉最新状态
    F-->>U: toast 反馈 + 重绘
    end
```

- **状态刷新串行化**：`loadState` 把 `doLoad` 串到 `stateChain` 上依次执行；写操作后调用 `loadState` 会排在在途轮询之后重新拉取，避免旧响应覆盖新数据；`doLoad` 在 `pendingOps > 0` 时跳过。
- **状态保护**：`render()` 只操作 `#taskList` / `#doneList` / `#fridgeList` / 摘要 / chip 等动态容器；`#modalBody` 由 `openModal` / `closeModal` 单独管理，轮询不重绘。
- **离线处理**：`api()` 捕获 `fetch` 异常或超时（`AbortController` 8s，错误带 `isNetwork=true`）→ `setOnline(false)` 显示 `#offlineBanner`（人话 + 重试）；收到任何 HTTP 响应（含 4xx/5xx）即 `setOnline(true)` 自动隐藏（服务可达，业务错误走 toast）。

### 3.1 可选语音摘要数据流（`voice.py`）

```mermaid
sequenceDiagram
    actor U as 用户/定时器
    participant V as voice.main
    participant S as server.build_state
    participant DB as family_board.db
    participant B as build_voice_summary
    participant M as mcporter
    participant X as 小度官方 MCP → 设备

    U->>V: python -m family_board.voice [--dry-run]
    V->>S: build_state(--db 或默认 DB)
    S->>DB: get_state + domain 附 expiry/due
    DB-->>B: today / members / items
    B-->>V: ≤500 字符摘要（超预算自动截短）
    alt --dry-run
        V-->>U: 只打印，不发网
    else 发送
        V->>M: call xiaodu.list_user_devices → 选唯一在线设备
        V->>M: call xiaodu.xiaodu_speak text/cuid/client_id
        M->>X: 官方 MCP（需互联网 + 用户授权）
        X-->>M: content 文本
        M-->>V: 仅“文本发送成功”视为成功
    end
```

- 摘要排序优先级：食材 expired/today/soon + 待办 overdue/today/upcoming（≤3 天）；同档按距今天数、食材先于待办、id 排序
- 字符预算：`MAX_SPEAK_CHARS=500`（实测 491 字完整播报，766 字被接口拒绝）；从最少优先级末尾裁掉，`另有 N 项未播报，请打开家庭看板查看`
- 权限：`mcporter` 的用户目录配置持有 `xiaodu` MCP token；本仓库无 token、无小度依赖包，`dependencies=[]` 不变

**页面路径**（与 CLI 共用同一个 `voice.build_voice_summary` / `voice.speak_text`）：

1. 顶栏「小度语音」/ 手机「更多→小度语音」→ `openVoiceModal()` → `GET /api/voice/summary` → textarea 预填 `text` 与 `chars` / `max_chars`（默认上限 500）；textarea 用 `Array.from(...).length` 按 Unicode 码点计数（与 Python `len` 对齐）
2. 提交 `POST /api/voice/speak` `{"text": "..."}` → 服务端 strip、校验非空且 ≤500 → 全局 `_VOICE_SPEAK_LOCK` 串行调用 `voice.speak_text(text)` → 成功返回 `{"ok": true, "chars": N}`；空/超长 400；`voice.VoiceError` 记 WARNING 并回 502 `{"error": ...}`（不关闭前端弹窗、不丢文字）
3. 前端发送中禁用 textarea 和提交按钮，防止重复；成功 `closeModal()` + toast「已发送到小度（N 字）」，失败恢复输入并显示错误；`api(..., 60000)` 给该请求 60s 超时。该弹窗不写数据库，只调用外部语音；同样受既有无鉴权 LAN 信任模型约束
- 反向只读：官方 `xiaodu_list_device_history` 可查最近 50 条交互的 `query`/`reply`（按 `trigger=voice` 过滤用户语音），不是实时音频流；本机实测 `xiaodu_record_audio` 走 RTC 失败并意外触发小度来电，**不要调用**

## 4. HTTP API

所有 JSON 响应 `Content-Type: application/json; charset=utf-8`、`Cache-Control: no-store`；静态资源 `Cache-Control: no-cache`。错误统一 `{"error": "中文可读信息"}`。

| 方法 | 路径 | 请求体 / 说明 | 成功响应 |
|---|---|---|---|
| GET | `/`、`/index.html`、`/app.js`、`/style.css` | 静态前端（白名单 `_STATIC_FILES`） | 对应文件（缺文件 404 JSON） |
| GET | `/api/health` | 健康检查 | `200 {"ok": true}` |
| GET | `/api/state` | 全量状态 | `200 {"today", "members", "items", "summary"}`；fridge 条目附 `expiry`、task 条目附 `due`；`summary = {"expired","today","soon","total"}` |
| POST | `/api/members` | `{"name", "color"?}`；`color` 缺省从 `PALETTE` 自动分配 | `201 {"member"}`；重名 `409`；非法 `400` |
| PATCH | `/api/members/<id>` | `{"name"?, "color"?}`（局部更新） | `200 {"member"}`；不存在 `404`；重名 `409` |
| DELETE | `/api/members/<id>` | 删除成员；`items` 的 `assignee_id` / `created_by` / `completed_by` 置空，条目保留 | `200 {"ok": true, "unassigned": n}`（n = 原 `assignee_id` 指向该成员的条目数） |
| POST | `/api/items` | `{"kind": "task"\|"fridge", "title", "note"?, "assignee_id"?, "created_by"?, "due_date"?, "expires_on"?}`；task 用 `due_date`，fridge 用 `expires_on` | `201 {"item"}`（已附 `due` / `expiry`） |
| PATCH | `/api/items/<id>` | 局部更新 `title` / `note` / `assignee_id` / `due_date` / `expires_on` / `status` / `actor_id`；`status` 改为 `done` 时写 `completed_by=actor_id`、`completed_at`；改回 `todo` 清空；fridge 忽略 status | `200 {"item"}` |
| DELETE | `/api/items/<id>` | 删除条目（冰箱「用掉了」/「扔掉了」与待办「删除」都走此接口，确认在前端） | `200 {"ok": true}` |
| DELETE | `/api/items/done` | 清空所有已完成 task（fridge 不受影响） | `200 {"deleted": n}` |
| GET | `/api/voice/summary` | 当前状态生成的小度播报预填文本 | `200 {"text", "chars", "max_chars": 500}` |
| POST | `/api/voice/speak` | `{"text": "..."}`（strip 后非空、≤500 字）；`_VOICE_SPEAK_LOCK` 串行调 `voice.speak_text` | `200 {"ok": true, "chars": n}`；空/超长 `400`；MCP/授权失败 `502 {"error"}` |

**错误映射**（`Handler._dispatch`）：

| 异常 / 场景 | 状态码 |
|---|---|
| `ValidationError`（非法 JSON、非对象、超 64KiB、字段长度/日期/kind/status/成员引用非法） | `400` |
| `NotFoundError`（成员/条目不存在、非法 id 片段、未知路径） | `404` |
| `ConflictError`（成员重名） | `409` |
| 其他异常 | `500 {"error": "服务器内部错误"}`，并写 ERROR 日志（含 `stack_trace`） |
| `voice.VoiceError`（仅语音接口显式捕获） | `502 {"error": str(exc)}`，并写 WARNING 日志 |

所有请求在派发前由 `_prepare_body` 处理 body，避免早返回 4xx 时在 keep-alive 连接上残留未读字节：`Content-Length` 必须至多一个且为非空 ASCII 纯十进制数字（含 GET 带 body 时先读完再路由）；所有 `Transfer-Encoding`（含 `chunked`/`identity`）、重复/非法/空 `Content-Length` 一律回 `400` 并关闭连接；`Content-Length > 64KiB` 时若 ≤ 1MiB 先读完丢弃再回 `400`，否则直接回 `400`，两种情况都带 `Connection: close` 并关闭连接。

## 5. 数据模型（SQLite）

迁移：`_ensure_schema` 读取 `PRAGMA user_version`，按 `_MIGRATIONS` 映射 `range(version + 1, SCHEMA_VERSION + 1)` 逐级执行；`_migrate_v1` 建表（`CREATE TABLE IF NOT EXISTS ...`）并写 `PRAGMA user_version = 1`，幂等。每个 `_migrate_vN` 只写自己的版本号 `PRAGMA user_version = N`；后续新增 `_migrate_v2` 时递增 `SCHEMA_VERSION` 并登记到 `_MIGRATIONS`，不会跳步。每连接 `PRAGMA foreign_keys = ON`。

**`members`**

| 列 | 类型/约束 | 说明 |
|---|---|---|
| `id` | INTEGER PRIMARY KEY AUTOINCREMENT | 成员编号 |
| `name` | TEXT NOT NULL COLLATE NOCASE UNIQUE | 去空白后 1–20 字符 |
| `color` | TEXT NOT NULL | `#RRGGBB`（小写），缺省从 `PALETTE` 选未用色 |
| `created_at` | TEXT NOT NULL DEFAULT `datetime('now','+8 hours')` | 首次写入（东八） |
| `updated_at` | TEXT NOT NULL DEFAULT `datetime('now','+8 hours')` | 最近更新（东八） |

**`items`**

| 列 | 类型/约束 | 说明 |
|---|---|---|
| `id` | INTEGER PRIMARY KEY AUTOINCREMENT | 条目编号 |
| `kind` | TEXT NOT NULL CHECK IN (`task`,`fridge`) | 类型 |
| `title` | TEXT NOT NULL | 去空白后 1–100 字符 |
| `note` | TEXT NOT NULL DEFAULT `''` | ≤ 500 字符 |
| `status` | TEXT NOT NULL DEFAULT `todo` CHECK IN (`todo`,`done`) | 仅 task 使用；无 `doing` |
| `assignee_id` | INTEGER FK → `members(id)` ON DELETE SET NULL | 空 =「全家」 |
| `created_by` | INTEGER FK → `members(id)` ON DELETE SET NULL | 创建人（空显示「未指定」） |
| `due_date` | TEXT | task 截止日 `YYYY-MM-DD` 或 NULL |
| `expires_on` | TEXT | fridge 到期日 `YYYY-MM-DD` 或 NULL |
| `completed_by` | INTEGER FK → `members(id)` ON DELETE SET NULL | 完成人；重开/删除成员时置空 |
| `completed_at` | TEXT | 完成时间（东八 `YYYY-MM-DD HH:MM:SS`）；重开时清空 |
| `created_at` | TEXT NOT NULL DEFAULT `datetime('now','+8 hours')` | 首次写入 |
| `updated_at` | TEXT NOT NULL DEFAULT `datetime('now','+8 hours')` | 最近更新 |

删除成员由 `delete_member` 在同一事务内先 `UPDATE items` 将三处引用按条件置空并更新 `updated_at`，再 `DELETE FROM members`；读取层同时有 `ON DELETE SET NULL` 兜底。

## 6. 到期规则与展示口径

`expiry_info`（fridge，基准为 `GET /api/state` 返回的东八 `today`）：

| 条件 | state | 卡片文字 | 颜色（同时有文字） |
|---|---|---|---|
| `expires_on < today` | `expired` | `已过期 N 天` | 红（`#fde8e3` / `#a52a1e`） |
| `== today` | `today` | `今天到期` | 橙（`#fdeed6` / `#94560a`） |
| 1–3 天后 | `soon` | `还有 N 天` | 黄（`#fbf3c9` / `#756000`） |
| > 3 天 | `ok` | `还有 N 天` | 绿（`#e4f2e8` / `#2f6b4f`） |
| 未填/空 | `none` | `无日期` | 灰（`#eee8dd` / `#6b6154`） |

摘要 `fridge_summary` 口径与卡片一致：「已过期 X · 今天到期 Y · 1–3 天后到期 Z（不含今天）」；`soon` 不含今天，`total` 含无日期条目。冰箱列表按 `expires_on` 升序、无日期排最后、同日期按 id。

`due_info`（task）：`overdue` → `已逾期 N 天`；`today` → `今天截止`；`upcoming` → `还有 N 天`；`none` → 空标签。待办按 `due_date` 升序、无截止日排最后、同日期按 id；逾期/今天分别高亮左边框与徽标。

## 7. 前端交互要点

- **顶部栏**：`我是谁` chip（`localStorage["fb_me"]` 存成员 id）+ 连接状态 + 刷新/成员管理（`< 900px` 时收进「更多」菜单）。
- **吸顶摘要**：冰箱计数 + 待办未完成数（含逾期数）；点冰箱摘要平滑滚动到冰箱区；摘要按钮与所有主操作触控目标 ≥ 40px。
- **布局**：手机（< 900px）单列，`fridge-section` 通过 `order: -1` 前置（打开即见冰箱快捷添加）；≥ 900px `.board-main` 两栏（待办 / 已完成）+ 冰箱卡片 `auto-fill` 网格并排。输入框 16px 防 iOS 缩放，`focus-visible` 可见，`prefers-reduced-motion` 降级。
- **只看我的**：`onlyMine` 状态；作用于待办与已完成（保留 `assignee_id === null` 的「全家」条目），顶部显示橙色筛选条「只看：{name}（我负责的 + 全家） ×」；冰箱区不受影响；换人（`setActor`）自动关闭并 toast 提示。
- **待办**：快捷输入 + 可见「添加」按钮（保留回车）；「＋ 负责人 / 截止日 / 备注」与卡片「编辑」共用 `openTaskModal`。未选「我是谁」时首次成功操作在 toast 末尾轻提示可点顶部选择（`actorHint`）。完成 → `PATCH status=done, actor_id=me`；已完成折叠区显示完成人与完成时间（`completed_by` 为空显示「未指定」）与负责人徽标（未指派显示「全家」），可「重新打开」或「清空已完成」（确认后 `DELETE /api/items/done`，文案说明全部 N 条且冰箱不受影响）；清空按钮禁用态始终由当前已完成数量决定。
- **冰箱**：快捷添加的名称输入 + 到期 chips（今天 / 明天 / 3天后 / 7天后 / 无日期 / 自定义日期）；日期基于服务端 `state.today` 计算（`addDays`），默认选中「无日期」，提交后复位；「用掉了」「扔掉了」分别确认后 `DELETE /api/items/{id}`；「详细添加」/「编辑」走 `openFridgeModal`。
- **成员管理**：新增只填名字（色板可选 / 默认自动配色）；编辑行内改名换色；删除确认文案含「名下 N 个条目将变为未分配（全家），历史完成人不再显示」，N 由前端按 `items.assignee_id === member.id` 统计（与后端 `unassigned` 口径一致）；若删除的是当前「我是谁」则清空 `fb_me` 与 `onlyMine`。
- **安全渲染**：所有用户数据经 `el(tag, className, text)` / `textContent` 写入，不拼 `innerHTML`。

## 8. 日志

- 路径：`logs/<runstamp>/app.jsonl`（默认 `runstamp = YYYY-MM-DD-HHMMSS` 东八；`--log-dir` 可覆盖根目录）；每行一个 JSON：`timestamp`（ISO 带 `+08:00`）/ `level` / `module` / `message`，可选 `context`、`error_type`、`stack_trace`。
- 同时写 stdout（`JsonlLogger.__init__` 对文本流 `reconfigure(encoding="utf-8")`），供 dev-console 日志面板采集；`pythonw` 无 stdout 时自动跳过不报错。
- 敏感键（`api_key` / `apikey` / `password` / `token` / `secret` / `email` / `phone` / `authorization`）递归掩码为 `***`。
- 写操作成功写 INFO（`"<METHOD> <path>"`，`context.status` 为真实返回码 200/201）；校验失败写 WARNING；未捕获异常写 ERROR（含 `error_type`、`stack_trace`、`context`）。轮询 `GET /api/state` 不记日志避免刷屏。
- 启动日志 `module=main` 包含本机地址；仅当 `--host 0.0.0.0` 时附加局域网地址（与 mermaid-viewer 一致）；`make_server` 在未传入 logger 时创建默认 `JsonlLogger()`。

## 9. 测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_expiry.py` | `expiry_info` 昨天/今天/3天/4天/None/非法日期；`fridge_summary` 不把今天算入 `soon` 且忽略 task；`due_info` 各状态 |
| `tests/test_db.py` | 迁移幂等与时间列；成员 CRUD、自动配色、校验、重名；条目 CRUD/校验/完成与重开/fridge 忽略 status；删除成员置空引用与 `unassigned` 仅计 assignee；未知 `actor_id` 报错；清空已完成只删 done task；`get_state` |
| `tests/test_logger.py` | JSONL 文件 + stdout 一致、敏感字段掩码、错误字段、无 stdout 容错、强制 UTF-8 编码 |
| `tests/test_server.py` | 临时 DB + 随机端口 + `urllib`/raw socket：health/state/summary、成员与条目 CRUD、部分 PATCH 与重名、完成人/时间、删除成员计数、清空已完成、错误映射 400/404/409、静态页面 200 与关键标记、日志真实状态码、keep-alive 超大/非法/chunked body 400+关闭、GET 带 body 对齐、非 ASCII 数字 id 返回 404；语音 5 例：summary 预填/新增食材、speak 去空白只调一次 MCP、空与 501 字 400 无调用、VoiceError→502、页面含 voiceBtn/voiceBtnMobile/openVoiceModal |
| `tests/test_voice.py` | 空看板摘要、紧急食材/待办文案与优先级、排除已完成/远期/无日期标题、500 字硬上限与省略提示、在线设备选择（唯一/多台/--device）、`speak_text` 成功判据、超长拒绝不发请求、CLI `--dry-run` |

浏览器实测（2026-12-27，Playwright Chromium headless，脚本不入库）：desktop 1280×900、mobile 375×812 与 800×900 共 **44 项断言**，覆盖成员/我是谁/只看我的、任务全链路、冰箱 chips 与用掉了/扔掉了、摘要口径、弹窗输入保护、离线人话横幅与重连、删除成员确认文案、375px 无横向溢出与冰箱区前置、触控目标 ≥ 40px（含摘要按钮实际高度 41.7px）、800px 仍走手机顶栏（< 900px 断点）、清空已完成按钮禁用态，详见 ROADMAP。

## 10. 运行与边界

- 启动：`uv run --package family-board family-board`（入口 `family_board.server:main`）或 `python -m family_board`；参数 `--host`（默认 `0.0.0.0`）、`--port`（默认 `8130`）、`--db`、`--log-dir`。
- 可选语音：`uv run --package family-board python -m family_board.voice --dry-run` / 同命令不加 dry-run / `--text "..."` / `--device 名称`。入口 `family-board-voice` 需下次 `uv sync --all-packages --extra qq --extra vector` 后生成；`mcporter` 需已授权小度 MCP，token 在仓库外。需互联网，摘要是直接读 DB 的 CLI 路径，不依赖 HTTP 服务在跑；不自动创建定时任务。
- dev-console：`apps/dev-console/services.json` 的 `family-board` 条目以 `.venv\Scripts\pythonw.exe -m family_board --host 0.0.0.0 --port 8130` 启动，`cwd=apps/family-board`，`match=["family_board","--port 8130"]`，`ports=[8130]`，`frontend=http://127.0.0.1:8130/`；修改后需重启 dev-console 生效。
- 安全边界：按用户要求**无鉴权**，同局域网任何设备可读写，数据明文存本机 SQLite；默认监听 `0.0.0.0` 属家庭内网的有意设计，**不要暴露到公网**。
- 非目标：公网/HTTPS、登录权限多家庭、网页或手机系统消息推送、重复任务、独立购物清单/账单模块、离线编辑与冲突合并、i18n、二维码生成。小度语音摘要为可选页面入口/CLI 触发的百度云端 TTS，不是局域网内推送。
