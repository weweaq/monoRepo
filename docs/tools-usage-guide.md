# 新增工具使用指导（bilibili-cli / sgcc-power / 华为训练营 MCP）

> 日期：2026-12-30（2026-12-31 补充 Phoenix）
> 适用环境：本机 Windows，主要路径位于 `D:\AAAmyPrj\github`
> 本文覆盖：B 站命令行工具、国网电费仪表盘、华为运动健康 MCP、Arize Phoenix LLM 追踪。

---

## 1. bilibili-cli（B 站命令行工具）

### 1.1 位置与当前状态

| 项 | 值 |
|---|---|
| 本地源码 | `D:\AAAmyPrj\github\myrepos\bilibili-cli` |
| 安装方式 | 已用 editable 模式装入 miniconda，`bili` 命令直接使用本地源码 |
| 可执行文件 | `D:\softwares\miniconda\Scripts\bili.exe` |
| 登录凭证 | `C:\Users\<你>\.bilibili-cli\credential.json` |

> 本仓库相对上游增加了观看历史进度展示：`normalize_history_item` 会输出 `duration_seconds`、`duration`、`progress_seconds`、`progress`、`progress_percent`。
> B 站历史接口本身已返回 `duration` 和 `progress`，不需要额外传 `process` 参数。

### 1.2 登录与账号

```powershell
bili login      # 终端显示二维码，用 B 站手机 App 扫码确认
bili status     # 查看当前登录状态
bili whoami     # 查看登录用户详细资料
bili logout     # 注销并清除本地凭证
```

### 1.3 查看观看历史（含已看时长）

```powershell
bili history --max 10             # 默认输出（非 TTY 为 YAML）
bili history --max 10 --json      # JSON 输出
bili history --max 10 --yaml      # YAML 输出，推荐给 AI Agent
bili history --page 2 --max 20    # 翻页
```

返回项包含以下字段：

| 字段 | 说明 |
|---|---|
| `duration_seconds` / `duration` | 视频总时长（秒 / 可读时间） |
| `progress_seconds` / `progress` | 已观看秒数 / 可读时间 |
| `progress_percent` | 已看进度百分比（保留 1 位小数） |
| `viewed_at` | 最近观看时间 |
| `bvid` / `title` / `author` | 视频标识、标题、UP 主 |

示例输出片段：

```yaml
- id: BV1pLUpz3ETE
  title: 【寅子合集 弹幕版】ALL PASSENGERS BUCKLE UP Demo
  author: CSTG喵酱
  viewed_at: '2026-12-30T15:02:31'
  duration_seconds: 4831
  duration: '1:20:31'
  progress_seconds: 7
  progress: 00:07
  progress_percent: 0.1
```

### 1.4 其他常用命令

```powershell
bili video BV1xx...          # 视频详情
bili user "UP主名字"          # 搜索/查看 UP 主
bili user-videos <uid> --max 20
bili search "关键词"
bili hot / bili rank         # 热门/排行榜
bili feed                    # 关注动态时间线
bili favorites               # 收藏夹
bili watch-later             # 稍后再看
```

### 1.5 维护与排障

- 修改源码后无需重新安装，editable 安装会直接生效；如换环境重装：
  ```powershell
  & "D:\softwares\miniconda\Scripts\pip.exe" install -e D:\AAAmyPrj\github\myrepos\bilibili-cli --no-deps
  ```
- 若提示未登录：重新执行 `bili login`。
- 注意：不要直接在本机已有真实凭证的环境下跑认证相关 pytest 用例，部分测试未完全隔离真实凭证路径，可能清理 `~/.bilibili-cli/credential.json`。

---

## 2. sgcc-power（网上国网电费/用电量仪表盘）

### 2.1 位置与当前状态

| 项 | 值 |
|---|---|
| 本地源码 | `D:\AAAmyPrj\github\sgcc-power` |
| 运行二进制 | `D:\AAAmyPrj\github\sgcc-power\sgcc-power.exe` |
| 数据目录 | `D:\AAAmyPrj\github\sgcc-power\data\` |
| 访问地址 | http://127.0.0.1:8099/ |
| 服务管理 | 已接入 dev-console，服务 id：`sgcc-power` |

已修复 Windows 下 SQLite 文件 URI 问题（`file://D:/...` 改为 `file:///D:/...`），否则启动会报 `history: read user_version: SQL logic error: out of memory (1)`。

### 2.2 启动、停止与验证

- 日常启停：打开 dev-console 仪表盘（http://127.0.0.1:8787/）操作「国家电网电费仪表盘 (sgcc-power)」；已配置 `frontend`，可直接点「打开」。
- 也可以直接命令行运行：
  ```powershell
  cd D:\AAAmyPrj\github\sgcc-power
  .\sgcc-power.exe
  ```
- 健康检查：
  ```powershell
  curl.exe http://127.0.0.1:8099/healthz
  curl.exe http://127.0.0.1:8099/api/accounts
  ```
  所有账号登录有效时 `/healthz` 返回 200；有未登录账号时返回 503。

### 2.3 首次使用与登录

1. 浏览器打开 http://127.0.0.1:8099/
2. 点击「去登录」，输入手机号、获取短信验证码并校验；
3. 登录成功后自动拉取户号数据，并在后台按 30 分钟周期刷新；
4. 新户号首次入库会自动补拉最多 730 天日用电历史。

目前配置中已保留账号 `152****6718`，可直接查看数据；如要添加更多账号/户号，重复上述短信登录流程即可。

### 2.4 页面能力与常用 API

- 仪表盘：可用余额/欠费/已结清、本月/上月电费、近 7/30/90 日峰谷平尖用电、月度账单、交费记录、停电通知、历史趋势与 CSV/JSON 导出。
- 常用接口（完整列表见项目 README）：

| 接口 | 说明 |
|---|---|
| `GET /api/state` | 完整状态快照 |
| `GET /api/accounts` | 账号列表与登录状态 |
| `GET /api/households` | 全部户号扁平视图 |
| `GET /api/summary` | 首个户号摘要 |
| `GET /api/history/daily?id=<id>&days=30` | 日用电明细（也支持 `from/to`） |
| `GET /api/history/monthly?id=<id>` | 跨年月度账单 |
| `GET /api/history/balance?id=<id>&days=90` | 余额走势 |
| `GET /api/history/payments?id=<id>&limit=200` | 交费记录 |
| `GET /api/history/export?id=<id>&type=daily\|monthly\|payments\|balance&format=csv\|json` | 导出 |
| `POST /api/refresh` | 立即触发后台刷新 |
| `POST /api/login/sms`、`POST /api/login/verify` | 短信登录 |
| `POST /api/logout?name=<账号名>` | 清除指定账号登录态 |

### 2.5 配置、数据与安全

- 数据文件均在 `data/`：
  - `config.enc`：账号配置（未设置 `SGCC_PASSPHRASE` 时为明文 JSON，含 token 和手机号，注意权限）
  - `history.db`：SQLite 历史库
  - `latest.json`：最近一次状态快照
- 常用环境变量：`SGCC_ADDR`（默认 `:8099`）、`SGCC_DATA_DIR`（默认 `./data`）、`SGCC_HISTORY`（`off` 可禁用历史库）、`SGCC_PASSPHRASE` / `SGCC_PASSPHRASE_FILE`（配置加密）、`SGCC_BASE_URL`、`SGCC_SM2_PUBLIC` / `SGCC_SM2_PRIVATE`、`SGCC_WEB_DIR`。
- 项目默认无登录鉴权，**不要直接暴露公网**，仅本机或可信内网使用。
- 注意：`/api/logout` 只清除 token，不会删除账号记录；要彻底删除某个账号，先停服务，编辑 `data/config.enc` 删除对应 `accounts` 条目后重启。存在未登录账号会让 `/healthz` 返回 503。

### 2.6 重新编译

源码更新后重新构建（当前环境 Go 1.26）：

```powershell
cd D:\AAAmyPrj\github\sgcc-power
$env:CGO_ENABLED = '0'
go build -trimpath -ldflags="-s -w" -o sgcc-power.exe ./cmd/sgcc-power
```

> 项目也提供 `docker-compose.yml` / `Dockerfile`；本机 Docker Desktop 已安装，但当前网络无法拉取 Docker Hub 基础镜像，因此采用本地 Go 编译直接运行。后续如网络可访问 Docker Hub，可执行 `docker compose up -d --build`。

---

## 3. huawei-training-camp-mcp-connector（华为运动健康 MCP）

### 3.1 位置与当前状态

| 项 | 值 |
|---|---|
| 本地源码 | `D:\AAAmyPrj\github\huawei-training-camp-mcp-connector` |
| 虚拟环境 | `D:\AAAmyPrj\github\huawei-training-camp-mcp-connector\.venv`（Python 3.13） |
| 依赖安装 | 已完成（requirements.txt） |
| 凭证存储 | Windows DPAPI：`%LOCALAPPDATA%\HuaweiTrainingCampMCP\credentials.dpapi` |
| 当前授权 | `VALID`（可解密） |
| 自检 | `DPAPI_MCP_CHECK=SUCCESS (14 tools; authenticated data query succeeded)` |

项目自带测试已通过：`319 passed, 12 skipped`。

### 3.2 授权登录（需本人操作）

```powershell
cd D:\AAAmyPrj\github\huawei-training-camp-mcp-connector
.\.venv\Scripts\python.exe -m scripts.auth_login
```

- 命令会打开独立 Edge 窗口；
- 在窗口中手动登录华为账号并打开/查看 Huawei Training Camp 的训练记录页面；
- 程序会捕获页面正常发出的成功请求，只保存必要请求头到本地 DPAPI 加密文件，不打印明文凭据；
- 不要把密码、验证码、请求头发给程序或写入代码仓库。

### 3.3 状态检查与连通性自检

```powershell
cd D:\AAAmyPrj\github\huawei-training-camp-mcp-connector
.\.venv\Scripts\python.exe -m scripts.auth_status
.\.venv\Scripts\python.exe -m scripts.test_dpapi_mcp
```

期望结果：

```text
CRED_STORE=dpapi
CREDENTIAL_STATUS=VALID (decryptable; no network request made)
RECOVERY_ROUTE=available

CRED_STORE=dpapi
DPAPI_MCP_CHECK=SUCCESS (14 tools; authenticated data query succeeded)
```

### 3.4 接入 AI 客户端（stdio MCP）

在支持 MCP 的客户端（如 Cherry Studio、Trae 等）中添加 stdio 服务，或直接粘贴以下 JSON：

```json
{
  "mcpServers": {
    "huawei-training-camp": {
      "command": "D:\\AAAmyPrj\\github\\huawei-training-camp-mcp-connector\\.venv\\Scripts\\python.exe",
      "args": ["-m", "src.huawei_health_mcp.server"],
      "cwd": "D:\\AAAmyPrj\\github\\huawei-training-camp-mcp-connector"
    }
  }
}
```

Cherry Studio 手工填写时：

| 配置项 | 值 |
|---|---|
| 类型 | stdio |
| 名称 | `huawei-training-camp` |
| 命令 | `D:\AAAmyPrj\github\huawei-training-camp-mcp-connector\.venv\Scripts\python.exe` |
| 参数 | `-m src.huawei_health_mcp.server` |
| 工作目录 | `D:\AAAmyPrj\github\huawei-training-camp-mcp-connector` |

连接成功后客户端应能看到 14 个工具。

### 3.5 能做什么（14 个 MCP 工具）

| 类别 | 工具 |
|---|---|
| 连通性 | `health_check` |
| 训练记录 | `get_recent_activities`、`get_activity_detail`、`get_training_summary`、`get_session_metrics` |
| 周期统计/对比 | `get_training_period_summary`、`get_training_period_comparison`、`get_training_weekly_trend`、`get_training_weekly_trend_delta` |
| 恢复状态 | `get_sleep_records`、`get_resting_heart_rate`、`get_hrv_stats` |
| 能力评估 | `get_athletic_performance`、`get_personal_bests` |

可以直接用自然语言向 AI 提问，例如：

- “我最近 7 天练了多少？和上一个 7 天比呢？”
- “分析我昨天那次跑步的心率和配速。”
- “最近 8 周跑量趋势如何？”
- “我最近睡眠怎么样？静息心率和 HRV 正常吗？”
- “我现在的跑力是多少？预测全马成绩？”
- “我的 5 公里 PB 是什么时候跑的？”

### 3.6 维护与排障

- 重跑测试（不需要凭证）：
  ```powershell
  cd D:\AAAmyPrj\github\huawei-training-camp-mcp-connector
  .\.venv\Scripts\python.exe -m pytest -q
  ```
- 遇到 401 / 认证过期：先跑 `scripts.auth_status`，确认失效后重新执行 `scripts.auth_login`，然后重启 MCP 服务。
- 偶发 `getaddrinfo failed` 属于网络/DNS 瞬时错误，可重试一次或检查网络。
- 兼容的环境变量模式：`HTC_AUTHORIZATION` / `HTC_CLIENT_ID`（仅建议在无法使用 DPAPI 的系统使用，不要写入仓库或分享）。

---

## 4. 与 withlanggraph 信息流集成

三个工具已接入 `apps/withlanggraph` 的日报/聊天/KG 链路，原则是**各工具负责本地持久化，withlanggraph 只读适配消费**：

- 电费：只读 `D:\AAAmyPrj\github\sgcc-power\data\history.db`（sgcc-power 自带增量刷新），新增信息源 `_SGCC`；可用环境变量 `SGCC_DB_PATH` 覆盖。
- 运动：华为 connector 新增 `data/health.db` 与增量同步脚本：
  - 手动同步：`cd D:\AAAmyPrj\github\huawei-training-camp-mcp-connector && .\.venv\Scripts\python.exe -m scripts.sync_health`（首次默认回溯 800 天，之后按 watermark - 2 天增量，幂等 upsert；只存摘要，不存高频采样详情）
  - withlanggraph scheduler 新增 `life-sync` job（`type="sync"`，每 4 小时执行一次）
  - 新增信息源 `_HEALTH`；可用环境变量 `HUAWEI_HEALTH_DB` / `HUAWEI_CONNECTOR_ROOT` / `HUAWEI_PYTHON` 覆盖。
- B 站：不落库；`bili_history` 工具已透出 `progress_seconds / progress_percent / finished / meaningful`，`_BILI` 日报源会展示“看完/已看 X/Y/点开即走”标记与当日观看概览。
- 聊天/伴随工具新增：`electricity_summary`、`health_summary`。
- KG 抽取：`_SGCC`、`_HEALTH` 的 `detail_body` 已加入 `events` 与 `patterns` 两个通道的素材路由。

---

## 5. Arize Phoenix（LLM 可观测性 / Trace 看板）

### 5.1 安装位置与当前状态

| 项 | 值 |
|---|---|
| 项目目录 | `D:\AAAmyPrj\github\phoenix` |
| 虚拟环境 | `D:\AAAmyPrj\github\phoenix\.venv` |
| 版本 | `arize-phoenix 19.18.0`（通过官方 PyPI 包安装，未拉取完整 GitHub 源码） |
| 启动入口 | `pythonw.exe -m phoenix.server.main serve --host 127.0.0.1 --port 6006` |
| 数据目录 | `D:\AAAmyPrj\github\phoenix\data`（`PHOENIX_WORKING_DIR`） |
| 访问地址 | http://127.0.0.1:6006/ |
| dev-console 服务 | `phoenix`（端口 6006，仪表盘可一键启停，带“打开”按钮） |

> 说明：上游仓库对象较多（30 万+），直接 `git clone` 很慢；服务端实际只需 `arize-phoenix` Python 包，所以用 `uv pip install arize-phoenix` 安装到独立虚拟环境，未占用 mono 主环境。首次冷启动需要导入大量依赖并做数据库迁移，可能等待 1～3 分钟；迁移完成后再次启动会快很多。

### 5.2 启动与查看

推荐通过 dev-console 管理：

```powershell
# 查看状态
$h = @{ "X-DevConsole-Token" = "dev-console-local" }
Invoke-RestMethod -Uri "http://127.0.0.1:8787/api/status" -Headers $h

# 启动 / 停止（POST JSON）
Invoke-RestMethod -Uri "http://127.0.0.1:8787/api/start"  -Method Post -Headers $h -ContentType "application/json" -Body '{"service":"phoenix"}'
Invoke-RestMethod -Uri "http://127.0.0.1:8787/api/stop"   -Method Post -Headers $h -ContentType "application/json" -Body '{"service":"phoenix"}'
```

启动完成后打开 http://127.0.0.1:6006/ ，左侧项目列表应能看到 `withlanggraph`。

也可以手动运行（在 `D:\AAAmyPrj\github\phoenix` 下）：

```powershell
$env:PHOENIX_WORKING_DIR = "D:\AAAmyPrj\github\phoenix\data"
.\.venv\Scripts\python.exe -m phoenix.server.main serve --host 127.0.0.1 --port 6006
```

### 5.3 withlanggraph 接入配置

追踪默认关闭，按需开启；关闭时不会导入 Phoenix / OpenTelemetry 依赖。

在 `apps/withlanggraph/.env` 中配置（本机已写入）：

```dotenv
PHOENIX_ENABLED=1
PHOENIX_ENDPOINT=http://127.0.0.1:6006/v1/traces
PHOENIX_PROJECT_NAME=withlanggraph
```

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PHOENIX_ENABLED` | 关闭 | `1/true/yes/on` 开启 |
| `PHOENIX_ENDPOINT` | `http://127.0.0.1:6006/v1/traces` | Phoenix OTLP HTTP 接收地址 |
| `PHOENIX_PROJECT_NAME` | `withlanggraph` | Phoenix UI 里的项目名 |

代码接入：

- `src/gacore/observability.py`：`init_tracing()` / `shutdown_tracing()`
  - 使用 `arize-phoenix-otel` 的 `register(batch=True, verbose=False)`
  - 使用 `openinference-instrumentation-langchain` 的 `LangChainInstrumentor`
  - 幂等、失败 open：依赖缺失或 collector 异常只告警，不影响 QQ / 调度主流程
- 入口初始化：`start.py`、`gacore/frontends/qq.py`、`gacore/scheduler.py`
- 退出时 `shutdown_tracing()` 会 `force_flush` 再关闭 exporter，避免丢失尾部 span
- 推荐依赖（`apps/withlanggraph/pyproject.toml` 的 optional extra `observability`）：
  - `arize-phoenix-otel>=0.17`
  - `openinference-instrumentation-langchain>=0.1`
- 当前已安装到 mono `.venv`：`arize-phoenix-otel 0.17.5`、`openinference-instrumentation-langchain 0.1.94`

> 注意：mono 使用单环境 `uv sync`，同步时如果不想丢掉这两个包，需要显式带 `--extra observability`（与 `--extra vector --extra qq` 一样）。

### 5.4 能看到什么 / 安全边界

- 每次 QQ 对话、工具调用、LangGraph 步骤、DeepSeek/LLM 请求会形成 trace；可在 UI 查看输入输出、耗时、token、工具参数与错误。
- Phoenix 只监听 `127.0.0.1:6006`，数据仅落本机 `D:\AAAmyPrj\github\phoenix\data`，不上传云端。
- Trace 会包含聊天内容与系统提示（和本地 `llm_requests.jsonl` 同等级隐私），不要将 Phoenix 端口暴露到公网。

### 5.5 验证与排障

- 已验证链路：`init_tracing()` + 本地 LangChain 调用 → `shutdown_tracing()` 强制 flush → Phoenix GraphQL 查询到项目 `withlanggraph` 的 trace（traceCount 从 0 变 1）。
- 排障记录：
  - Phoenix 默认工作目录 `C:\Users\<你>\.phoenix` 在当前受限终端可能无写权限；必须设置 `PHOENIX_WORKING_DIR=D:\AAAmyPrj\github\phoenix\data`。
  - 首次启动日志可能停在 SQL 迁移/依赖导入阶段，等端口 6006 返回 200 即可；日志在 dev-console 对应运行目录的 `services/phoenix.log`。
  - 若不想再收 trace：把 `PHOENIX_ENABLED` 改为 `0` 并重启 gacore；或先停止 Phoenix 服务（上报失败不会中断聊天）。
  - 当前 gacore 因成本原因处于停止状态；下次从 dev-console 启动 gacore 时会自动加载追踪配置并开始上报。
