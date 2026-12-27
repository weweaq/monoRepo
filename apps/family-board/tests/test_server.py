from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from family_board import db
from family_board.logger import JsonlLogger
from family_board.server import make_server


@pytest.fixture()
def app(tmp_path: Path) -> Iterator[SimpleNamespace]:
    db_path = tmp_path / "test.db"
    stream = io.StringIO()
    logger = JsonlLogger(log_dir=tmp_path / "logs", stream=stream, runstamp="test")
    httpd = make_server(db_path, host="127.0.0.1", port=0, logger=logger)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        yield SimpleNamespace(base=base, db_path=db_path, logger=logger, stream=stream, log_dir=tmp_path / "logs")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def call(
    base: str,
    method: str,
    path: str,
    body: object | None = None,
    *,
    raw: bytes | None = None,
) -> tuple[int, dict]:
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode("utf-8"))
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = resp.read()
            return resp.status, (json.loads(payload) if payload else {})
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return exc.code, (json.loads(payload) if payload else {})


def today_plus(days: int) -> str:
    return (date.fromisoformat(db.today_cst()) + timedelta(days=days)).isoformat()


def test_health_and_empty_state(app: SimpleNamespace) -> None:
    status, body = call(app.base, "GET", "/api/health")
    assert status == 200
    assert body == {"ok": True}

    status, state = call(app.base, "GET", "/api/state")
    assert status == 200
    assert state == {
        "today": db.today_cst(),
        "members": [],
        "items": [],
        "summary": {"expired": 0, "today": 0, "soon": 0, "total": 0},
    }


def test_static_frontend_files_are_served(app: SimpleNamespace) -> None:
    for path, content_type in (("/", "text/html"), ("/app.js", "javascript"), ("/style.css", "text/css")):
        with urllib.request.urlopen(app.base + path, timeout=5) as resp:
            assert resp.status == 200
            assert content_type in resp.headers["Content-Type"]
            body = resp.read()
            assert len(body) > 200
            if path == "/":
                html = body.decode("utf-8")
                assert "家庭看板" in html
                assert "app.js" in html
                assert "style.css" in html
                assert "offlineBanner" in html


def test_member_endpoints(app: SimpleNamespace) -> None:
    status, body = call(app.base, "POST", "/api/members", {"name": "小明"})
    assert status == 201
    member = body["member"]
    assert member["name"] == "小明"
    assert member["color"] in db.PALETTE

    status, body = call(app.base, "POST", "/api/members", {"name": "小明"})
    assert status == 409
    assert "已存在" in body["error"]

    status, body = call(app.base, "POST", "/api/members", {"name": "  "})
    assert status == 400
    assert body["error"]

    status, body = call(app.base, "PATCH", f"/api/members/{member['id']}", {"name": "小刚", "color": "#112233"})
    assert status == 200
    assert body["member"]["name"] == "小刚"
    assert body["member"]["color"] == "#112233"

    status, body = call(app.base, "DELETE", f"/api/members/{member['id']}")
    assert status == 200
    assert body == {"ok": True, "unassigned": 0}

    status, body = call(app.base, "DELETE", f"/api/members/{member['id']}")
    assert status == 404
    assert body["error"]

    assert call(app.base, "GET", "/api/state")[1]["members"] == []

    log_file = app.log_dir / "test" / "app.jsonl"
    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert any(r["message"].startswith("POST /api/members") for r in records)


def test_member_delete_reports_unassigned(app: SimpleNamespace) -> None:
    member = call(app.base, "POST", "/api/members", {"name": "小明"})[1]["member"]
    other = call(app.base, "POST", "/api/members", {"name": "小红"})[1]["member"]
    call(app.base, "POST", "/api/items", {"kind": "task", "title": "我的", "assignee_id": member["id"]})
    call(app.base, "POST", "/api/items", {"kind": "task", "title": "小红的", "assignee_id": other["id"]})

    status, body = call(app.base, "DELETE", f"/api/members/{member['id']}")
    assert status == 200
    assert body == {"ok": True, "unassigned": 1}

    items = call(app.base, "GET", "/api/state")[1]["items"]
    by_title = {item["title"]: item for item in items}
    assert by_title["我的"]["assignee_id"] is None
    assert by_title["小红的"]["assignee_id"] == other["id"]


def test_item_endpoints_completion_and_expiry(app: SimpleNamespace) -> None:
    member = call(app.base, "POST", "/api/members", {"name": "小明"})[1]["member"]

    status, body = call(
        app.base,
        "POST",
        "/api/items",
        {
            "kind": "task",
            "title": "交物业费",
            "note": "带门禁卡",
            "assignee_id": member["id"],
            "created_by": member["id"],
            "due_date": today_plus(5),
        },
    )
    assert status == 201
    task = body["item"]
    assert task["status"] == "todo"
    assert task["due"]["state"] == "upcoming"
    assert task["due"]["days"] == 5

    status, body = call(app.base, "PATCH", f"/api/items/{task['id']}", {"status": "done", "actor_id": member["id"]})
    assert status == 200
    done = body["item"]
    assert done["status"] == "done"
    assert done["completed_by"] == member["id"]
    assert done["completed_at"]

    status, body = call(app.base, "PATCH", f"/api/items/{task['id']}", {"status": "todo"})
    assert status == 200
    assert body["item"]["completed_by"] is None
    assert body["item"]["completed_at"] is None

    status, body = call(
        app.base,
        "POST",
        "/api/items",
        {"kind": "fridge", "title": "牛奶", "expires_on": today_plus(3)},
    )
    assert status == 201
    fridge = body["item"]
    assert fridge["expiry"]["state"] == "soon"
    assert fridge["expiry"]["label"] == "还有 3 天"

    call(app.base, "POST", "/api/items", {"kind": "fridge", "title": "过期酸奶", "expires_on": today_plus(-1)})
    call(app.base, "POST", "/api/items", {"kind": "fridge", "title": "今天到期", "expires_on": today_plus(0)})

    state = call(app.base, "GET", "/api/state")[1]
    assert state["summary"] == {"expired": 1, "today": 1, "soon": 1, "total": 3}
    fridges = [item for item in state["items"] if item["kind"] == "fridge"]
    assert {item["title"]: item["expiry"]["label"] for item in fridges} == {
        "过期酸奶": "已过期 1 天",
        "今天到期": "今天到期",
        "牛奶": "还有 3 天",
    }

    status, body = call(app.base, "PATCH", f"/api/items/{fridge['id']}", {"title": "酸奶", "expires_on": today_plus(4)})
    assert status == 200
    assert body["item"]["title"] == "酸奶"
    assert body["item"]["expiry"]["state"] == "ok"

    status, body = call(app.base, "DELETE", f"/api/items/{fridge['id']}")
    assert status == 200
    assert body == {"ok": True}


def test_clear_done_endpoint(app: SimpleNamespace) -> None:
    first = call(app.base, "POST", "/api/items", {"kind": "task", "title": "一"})[1]["item"]
    call(app.base, "POST", "/api/items", {"kind": "task", "title": "二"})
    call(app.base, "POST", "/api/items", {"kind": "fridge", "title": "牛奶"})
    call(app.base, "PATCH", f"/api/items/{first['id']}", {"status": "done"})

    status, body = call(app.base, "DELETE", "/api/items/done")
    assert status == 200
    assert body == {"deleted": 1}

    remaining = call(app.base, "GET", "/api/state")[1]["items"]
    assert sorted(item["title"] for item in remaining) == ["二", "牛奶"]


def test_error_mapping(app: SimpleNamespace) -> None:
    status, body = call(app.base, "POST", "/api/items", raw=b"{not json")
    assert status == 400
    assert body["error"]

    status, body = call(app.base, "POST", "/api/items", raw=b"[1, 2]")
    assert status == 400

    status, body = call(app.base, "POST", "/api/items", {"kind": "shopping", "title": "x"})
    assert status == 400
    assert body["error"]

    status, body = call(app.base, "POST", "/api/items", {"kind": "fridge", "title": "x", "expires_on": "2026/01/01"})
    assert status == 400

    status, body = call(app.base, "PATCH", "/api/items/999", {"title": "x"})
    assert status == 404
    assert body["error"]

    status, body = call(app.base, "PATCH", "/api/items/abc", {"title": "x"})
    assert status == 404

    status, body = call(app.base, "GET", "/api/nope")
    assert status == 404
    assert body["error"]

    status, body = call(app.base, "POST", "/api/nope", {})
    assert status == 404

    task = call(app.base, "POST", "/api/items", {"kind": "task", "title": "倒垃圾"})[1]["item"]
    status, body = call(app.base, "PATCH", f"/api/items/{task['id']}", {"status": "doing"})
    assert status == 400
    assert body["error"]
