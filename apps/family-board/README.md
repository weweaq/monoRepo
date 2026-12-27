# family-board — 家庭共用看板

局域网内家庭共用的轻量看板：**多成员待办 + 冰箱食材保质期**。手机、平板、电脑浏览器打开同一个地址，谁都能加、改、认领、完成；家庭内网使用，无登录/鉴权，数据只落本机 SQLite。

- 服务端 **Python 标准库 only**（`http.server` + `sqlite3`），前端原生 HTML/CSS/JS 零构建、零外链
- 单页不切 tab：首页吸顶摘要常驻（已过期 / 今天到期 / 1–3 天后到期（不含今天）+ 待办数），手机端冰箱区前置
- 手机优先：375px 单列无横向滚动、触控目标 ≥ 40px；≥ 900px 待办与已完成左右两栏、冰箱卡片并排
- 状态只有 `todo` / `done`；紧急度同时给**颜色 + 文字**，不看颜色也能判断

技术细节见 [docs/family-board-tech.md](docs/family-board-tech.md)，架构图见 [docs/architecture-flow.mmd](docs/architecture-flow.mmd)，执行记录见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 快速开始

```powershell
# 1. 安装成员依赖（首次）
uv sync --all-packages --extra qq --extra vector

# 2. 启动（默认绑定 0.0.0.0:8130，家庭同局域网可访问）
uv run --package family-board family-board
#    或指定参数：
uv run --package family-board family-board --host 127.0.0.1 --port 8130 --db <path>
#    或不经 workspace 入口：
uv run --package family-board python -m family_board
```

启动日志（JSONL）会打印本机地址 `http://127.0.0.1:8130/` 与局域网地址 `http://<电脑局域网IP>:8130/`。

## 怎么用

- **我是谁 / 换人**：顶部 chip 选择当前操作人（存浏览器 `localStorage`，仅作操作记录）。不选也能用，操作人记为「未指定」。
- **只看我的**：选好「我是谁」后可用；只看我负责的 +「全家」的待办（含已完成区），冰箱区不受影响；换人自动关闭并提示。
- **待办**：输入标题按回车或点「添加」即可存；「＋ 负责人 / 截止日 / 备注」展开完整表单。完成后进「已完成」区，显示完成人与完成时间；可重新打开或清空已完成（需确认）。
- **冰箱**：输入名称 + 点到期快捷按钮（今天 / 明天 / 3天后 / 7天后 / 无日期 / 自定义日期）+ 添加；卡片同时显示颜色与文字（已过期 N 天 / 今天到期 / 还有 N 天 / 无日期）。「用掉了」和「扔掉了」分开确认。
- **成员管理**：不强制添加成员；只填名字即可添加（颜色自动分配），可改名/换色/删除；删除前确认会写明「名下 N 个条目将变为未分配（全家），历史完成人不再显示」。
- **多端同步**：每 10 秒轮询 + 回到页面立即刷新；弹窗与快捷输入正在填写时不会被后台刷新覆盖或关闭。连不上服务时显示人话横幅「连不上看板，请确认电脑上的看板服务已启动」+ 重试。

## 数据、日志与 dev-console

- 数据库：`apps/family-board/data/family_board.db`（gitignored，说明见 [data/README.md](data/README.md)）
- 日志：`apps/family-board/logs/<runstamp>/app.jsonl`（JSONL，同时输出 UTF-8 JSONL 到 stdout 供 dev-console 日志面板查看）
- 已登记 `apps/dev-console/services.json`（端口 8130，`id=family-board`，`frontend=http://127.0.0.1:8130/`）；dev-console 启动时加载配置，**需重启 dev-console 后**仪表盘才会出现该服务

## 边界

- 仅家庭内网使用，**无鉴权**；不承诺超市/路上等外网访问（非目标见设计稿）
- 不做推送、不做重复任务、不做购物清单独立模块、不做离线编辑与冲突合并
- 设计稿与实施计划：`docs/superpowers/specs/2026-12-27-family-board-design.md`、`docs/superpowers/plans/2026-12-27-family-board.md`

## 测试

```powershell
uv run --no-sync pytest apps/family-board/tests -q
uv run --no-sync ruff check apps/family-board
```
