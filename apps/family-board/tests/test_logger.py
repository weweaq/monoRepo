from __future__ import annotations

import io
import json
from pathlib import Path

from family_board.logger import JsonlLogger


def test_logger_writes_jsonl_file_and_stdout_and_masks_secrets(tmp_path: Path) -> None:
    stream = io.StringIO()
    logger = JsonlLogger(log_dir=tmp_path, stream=stream, runstamp="2026-12-27-120000")

    logger.log(
        "INFO",
        "server",
        "创建成员",
        context={"id": 1, "name": "小明", "token": "abc", "nested": {"password": "p"}},
    )
    logger.log(
        "ERROR",
        "server",
        "处理请求失败",
        context={"path": "/api/items"},
        error_type="RuntimeError",
        stack_trace="Traceback ...",
    )

    log_file = tmp_path / "2026-12-27-120000" / "app.jsonl"
    assert log_file.exists()
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert stream.getvalue().splitlines() == lines

    first = json.loads(lines[0])
    assert first["level"] == "INFO"
    assert first["module"] == "server"
    assert first["message"] == "创建成员"
    assert "+08:00" in first["timestamp"]
    assert first["context"]["name"] == "小明"
    assert first["context"]["token"] == "***"
    assert first["context"]["nested"]["password"] == "***"

    second = json.loads(lines[1])
    assert second["level"] == "ERROR"
    assert second["error_type"] == "RuntimeError"
    assert second["stack_trace"] == "Traceback ..."
    assert second["context"] == {"path": "/api/items"}


def test_logger_forces_utf8_on_text_stream(tmp_path: Path) -> None:
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="gbk")
    logger = JsonlLogger(log_dir=tmp_path, stream=stream, runstamp="run-utf8")
    logger.log("INFO", "main", "中文日志")
    stream.flush()
    assert "中文日志" in raw.getvalue().decode("utf-8")


def test_logger_tolerates_missing_stdout(tmp_path: Path) -> None:
    logger = JsonlLogger(log_dir=tmp_path, stream=None, runstamp="run")
    logger.log("INFO", "main", "hello")
    log_file = tmp_path / "run" / "app.jsonl"
    assert json.loads(log_file.read_text(encoding="utf-8"))["message"] == "hello"
