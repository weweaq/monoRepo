# AGENTS.md — family-board 包级约定

> 本文件是 family-board 的特有约定，与根 AGENTS.md 配合使用。
> 冲突时以根 AGENTS.md 为准，并提 ADR 修订。

## 1. 项目定位

家庭内网共用的轻量看板：多成员待办 + 冰箱食材保质期。服务端 stdlib only（`http.server` + `sqlite3`），前端原生 HTML/CSS/JS 零构建、无 CDN/外链字体；单页同源托管静态资源与 JSON API。默认绑定 `0.0.0.0:8130`（手机局域网访问是核心场景，属**有意的家庭内网暴露**）；无登录/鉴权/权限，数据只落本机 SQLite。

## 2. 特有约定（本包独有，根规则未覆盖）

### 2.1 技术约束
- **stdlib only**：`dependencies = []`，不引第三方；前端不联网、零构建，改完即生效
- **无鉴权**：家庭内网信任环境，任何设备操作直接生效；不做多家庭/权限/公网部署
- **数据模型**：`items.kind` 仅 `task` / `fridge`；`status` 仅 `todo` / `done`（无 `doing`）；`assignee_id` 为空 =「全家」；删除成员时条目关联字段置空、条目保留
- **到期规则单一真源**：`domain.expiry_info` / `fridge_summary` / `due_info` 纯函数；摘要口径「已过期 X · 今天到期 Y · 1–3 天后到期 Z（不含今天）」，`soon` 不含今天；卡片同时显示颜色 + 文字
- **迁移**：R6，`_migrate_v1` + `PRAGMA user_version` + `_MIGRATIONS` 映射；每个 `_migrate_vN` 只写自己的 `PRAGMA user_version = N`，后续 schema 变更必须新增 `_migrate_v2`、递增 `SCHEMA_VERSION` 并登记到 `_MIGRATIONS`（`_ensure_schema` 按目标版本逐级执行），禁止手工 ALTER 旧库

### 2.2 前端不可破坏的交互契约
- 10 秒轮询 + `visibilitychange` 刷新只重绘动态列表/摘要；**不得覆盖快捷输入框、关闭或重绘已打开的弹窗**
- 删除条目、用掉了、扔掉了、清空已完成、删除成员均需确认；删除成员确认必须写明「名下 N 个条目将变为未分配（全家），历史完成人不再显示」
- 「只看我的」作用于待办区与已完成区（保留「全家」条目），冰箱区不受影响；换人自动关闭并轻提示
- 手机（< 900px）默认单列、冰箱区前置、无横向滚动、触控目标 ≥ 40px；≥ 900px 待办与已完成左右两栏、冰箱卡片并排
- 连不上服务必须显示人话横幅 + 重试按钮，不暴露原始报错
- 用户输入一律用 `textContent` 渲染（禁止拼 `innerHTML`）
- 小度语音弹窗：打开时从 `GET /api/voice/summary` 预填当前摘要，可编辑；空文本或 >500 字不能提交，发送中禁用防重复；失败留在弹窗展示错误，成功后关闭并 toast；`api` 在该调用上使用 60s 超时

### 2.3 日志
- 所有服务端日志走 `family_board.logger.JsonlLogger`（写 `logs/<runstamp>/app.jsonl` + 同步 UTF-8 JSONL 到 stdout 供 dev-console）；禁止 `print`
- 每条含 `timestamp`（+08:00）/ `level` / `module` / `message`；错误带 `error_type` / `stack_trace` / `context`；敏感键自动掩码

### 2.4 部署
- dev-console 受管条目在 `apps/dev-console/services.json`：端口 8130 唯一，`match=["family_board","--port 8130"]`，`cwd=apps/family-board`，用 `.venv\Scripts\pythonw.exe -m family_board --host 0.0.0.0 --port 8130`；改 `services.json` 需重启 dev-console 生效
- 运行时数据在 `data/`、日志在 `logs/`，均 gitignored；`data/README.md` 入库

### 2.5 小度语音摘要（页面入口 + CLI）
- `voice.py` 直接读 SQLite（`build_state(db)`）生成摘要，通过本机 `mcporter` 调小度官方智能终端 MCP 的 `xiaodu_speak`；**token 只在仓库外的 mcporter 配置里，不进仓库/日志/环境文件**
- 小度接口上限 **500 字符**；超限时 MCP 仍可能 `isError=false` 只在文本里报错，因此 `speak_text` 必须以返回文本含 `文本发送成功` 为成功
- 摘要只列紧急食材/待办；无日期、远期及已完成条目不列标题，截短时提示打开看板。改动摘要口径需同步 `tests/test_voice.py` 与 tech
- 需要互联网和授权，不是局域网离线推送；不自动建定时任务
- 反向查看只用只读 `xiaodu_list_device_history`（最近 50 条，可能延迟，不是实时流）；**不要调用 `xiaodu_record_audio`**——本机 Mini 实测失败且会意外触发小度来电
- HTTP 入口与 CLI 共用 `voice.build_voice_summary` / `speak_text`（单一摘要口径）；`POST /api/voice/speak` 用全局 `_VOICE_SPEAK_LOCK` 串行调用，`VoiceError` 映射 502，空文本/超 500 字是 400；页面无鉴权，能打开 LAN 页面的人都能触发

## 3. 代码地图

| 符号 | 类型 | 位置 | 作用 |
|------|------|------|------|
| `expiry_info` / `fridge_summary` / `due_info` | fn | `src/family_board/domain.py` | 到期紧急度、摘要计数、截止日状态纯函数 |
| `connect` / `init_db` / `_migrate_v1` / `get_state` | fn | `src/family_board/db.py` | 连接、迁移（user_version=1）、CRUD 与状态快照 |
| `create_member` / `update_member` / `delete_member` | fn | `src/family_board/db.py` | 成员 CRUD、自动配色、删除置空引用并返回未分配计数 |
| `create_item` / `update_item` / `delete_item` / `clear_done` | fn | `src/family_board/db.py` | 条目 CRUD、完成人/完成时间记录、清空已完成 |
| `ValidationError` / `NotFoundError` / `ConflictError` | class | `src/family_board/db.py` | 映射 HTTP 400 / 404 / 409 |
| `JsonlLogger.log` | fn | `src/family_board/logger.py` | JSONL 文件 + stdout，UTF-8，敏感字段掩码 |
| `make_server` / `main` | fn | `src/family_board/server.py` | 创建 `FamilyBoardServer`、CLI 入口（默认 0.0.0.0:8130） |
| `Handler` | class | `src/family_board/server.py` | 路由 `/api/*` 与静态前端，统一错误映射与日志 |
| `build_state` / `_enrich_item` | fn | `src/family_board/server.py` | 给条目附加 `expiry` / `due` 并生成 `summary` |
| `build_voice_summary` / `_candidates` / `select_online_device` / `speak_text` / `main` | fn | `src/family_board/voice.py` | ≤500 字语音摘要、选择在线设备并通过 mcporter 调 `xiaodu_speak`；CLI 支持 `--dry-run/--text/--device/--db` |
| `openVoiceModal` / `updateCount` | fn | `public/app.js` | 顶栏/手机菜单的「小度语音」弹窗：预填摘要、可改文字、500 字计数、防重复发送、成功/失败反馈 |
| `loadState` / `render` / `mutate` | fn | `public/app.js` | 串行状态刷新、分区渲染、带 pendingOps 的请求 |
| `openTaskModal` / `openFridgeModal` / `renderMembersModal` / `openActorModal` | fn | `public/app.js` | 表单、成员管理、我是谁/换人弹窗 |
| `askConfirm` / `toast` | fn | `public/app.js` | 统一确认弹窗与轻提示 |

## 4. 目录结构

```
family-board/
├── pyproject.toml        # workspace 成员 + [project.scripts] family-board / family-board-voice
├── .gitignore            # data/*（保留 README）+ logs/
├── src/family_board/     # __init__ / domain / db / logger / server / voice / __main__
├── public/               # index.html / style.css / app.js（原生零构建）
├── tests/                # test_expiry / test_db / test_logger / test_server / test_voice
├── data/                 # 运行时 SQLite（gitignored，留 README）
├── docs/                 # ROADMAP.md / family-board-tech.md / architecture-flow.mmd
└── AGENTS.md             # 本文件
```

## 5. 常用命令

```powershell
uv run --package family-board family-board
uv run --package family-board python -m family_board.voice --dry-run
uv run --no-sync pytest apps/family-board/tests -q
uv run --no-sync ruff check apps/family-board
# 访问: http://127.0.0.1:8130/ （局域网 http://<电脑IP>:8130/）
```
