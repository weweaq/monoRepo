# data — family-board 运行时数据

本目录存放家庭看板的运行时 SQLite 数据库，默认路径 `apps/family-board/data/family_board.db`（由 `family_board.server.DEFAULT_DB_PATH` 决定，可用 `--db` 覆盖）。

- 由 `family_board.server.make_server` → `family_board.db.init_db` 首次启动时自动创建并执行 `_migrate_v1`（`PRAGMA user_version = 1`）。
- 目录内容被 `.gitignore` 忽略（根 R11），仅本 README 入库。
- 重置数据：停止服务后删除 `family_board.db` 即可，下次启动自动重建空库。
- 运行日志不在本目录：见 `apps/family-board/logs/<runstamp>/app.jsonl`（同样 gitignored）。
