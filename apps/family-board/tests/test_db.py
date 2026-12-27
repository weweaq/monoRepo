from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from family_board import db
from family_board.db import ConflictError, NotFoundError, ValidationError


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "family_board.db"


def test_migration_is_idempotent_and_tables_have_timestamps(db_path: Path) -> None:
    db.init_db(db_path)
    db.init_db(db_path)

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        for table in ("members", "items"):
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            assert {"created_at", "updated_at"} <= cols
    finally:
        conn.close()


def test_today_cst_matches_shanghai_date() -> None:
    expected = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    assert db.today_cst() == expected
    assert db.SCHEMA_VERSION == 1


def test_member_crud_and_auto_color(db_path: Path) -> None:
    alice = db.create_member(db_path, "小明")
    bob = db.create_member(db_path, "小红")

    assert alice["color"] in db.PALETTE
    assert bob["color"] in db.PALETTE
    assert alice["color"] != bob["color"]
    assert alice["created_at"] and alice["updated_at"]

    with pytest.raises(ConflictError):
        db.create_member(db_path, "小明")

    renamed = db.update_member(db_path, alice["id"], name="小刚", color="#112233")
    assert renamed["name"] == "小刚"
    assert renamed["color"] == "#112233"

    with pytest.raises(ConflictError):
        db.update_member(db_path, bob["id"], name="小刚")

    assert [m["name"] for m in db.list_members(db_path)] == ["小刚", "小红"]

    db.delete_member(db_path, bob["id"])
    assert [m["name"] for m in db.list_members(db_path)] == ["小刚"]
    with pytest.raises(NotFoundError):
        db.delete_member(db_path, bob["id"])


def test_member_validation(db_path: Path) -> None:
    with pytest.raises(ValidationError):
        db.create_member(db_path, "   ")
    with pytest.raises(ValidationError):
        db.create_member(db_path, "x" * 21)
    with pytest.raises(ValidationError):
        db.create_member(db_path, "小明", color="red")
    with pytest.raises(NotFoundError):
        db.update_member(db_path, 999, name="x")


def test_item_crud_task_and_fridge(db_path: Path) -> None:
    member = db.create_member(db_path, "小明")

    task = db.create_item(db_path, kind="task", title="交物业费")
    assert task["status"] == "todo"
    assert task["note"] == ""
    assert task["assignee_id"] is None
    assert task["due_date"] is None
    assert task["expires_on"] is None

    fridge = db.create_item(
        db_path,
        kind="fridge",
        title="牛奶",
        note="2 盒",
        expires_on="2026-12-30",
        created_by=member["id"],
    )
    assert fridge["kind"] == "fridge"
    assert fridge["expires_on"] == "2026-12-30"
    assert fridge["created_by"] == member["id"]

    updated = db.update_item(
        db_path,
        task["id"],
        title="交物业费（周五前）",
        note="带门禁卡",
        assignee_id=member["id"],
        due_date="2027-01-02",
    )
    assert updated["title"] == "交物业费（周五前）"
    assert updated["note"] == "带门禁卡"
    assert updated["assignee_id"] == member["id"]
    assert updated["due_date"] == "2027-01-02"

    db.delete_item(db_path, task["id"])
    assert [i["id"] for i in db.list_items(db_path)] == [fridge["id"]]
    with pytest.raises(NotFoundError):
        db.delete_item(db_path, task["id"])
    with pytest.raises(NotFoundError):
        db.update_item(db_path, 999, title="x")


def test_item_validation(db_path: Path) -> None:
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="shopping", title="x")
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="task", title="   ")
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="task", title="x" * 101)
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="fridge", title="x", note="n" * 501)
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="task", title="x", due_date="2026/12/30")
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="fridge", title="x", expires_on="2026-02-30")
    with pytest.raises(ValidationError):
        db.create_item(db_path, kind="task", title="x", assignee_id=999)


def test_member_delete_nulls_refs_and_counts_unassigned(db_path: Path) -> None:
    alice = db.create_member(db_path, "小明")
    bob = db.create_member(db_path, "小红")
    mine = db.create_item(db_path, kind="task", title="我的任务", assignee_id=alice["id"], created_by=alice["id"])
    another = db.create_item(db_path, kind="fridge", title="牛奶", assignee_id=alice["id"])
    bobs = db.create_item(db_path, kind="task", title="小红的任务", assignee_id=bob["id"], created_by=bob["id"])
    done = db.create_item(db_path, kind="task", title="已完成", assignee_id=bob["id"])
    db.update_item(db_path, done["id"], status="done", actor_id=alice["id"])

    unassigned = db.delete_member(db_path, alice["id"])
    assert unassigned == 2

    items = {i["id"]: i for i in db.list_items(db_path)}
    assert items[mine["id"]]["assignee_id"] is None
    assert items[mine["id"]]["created_by"] is None
    assert items[another["id"]]["assignee_id"] is None
    assert items[bobs["id"]]["assignee_id"] == bob["id"]
    assert items[done["id"]]["assignee_id"] == bob["id"]
    assert items[done["id"]]["completed_by"] is None
    assert items[done["id"]]["completed_at"] is not None


def test_task_done_records_actor_and_reopen_clears(db_path: Path) -> None:
    member = db.create_member(db_path, "小明")
    task = db.create_item(db_path, kind="task", title="倒垃圾")

    done = db.update_item(db_path, task["id"], status="done", actor_id=member["id"])
    assert done["status"] == "done"
    assert done["completed_by"] == member["id"]
    assert done["completed_at"]

    reopened = db.update_item(db_path, task["id"], status="todo", actor_id=member["id"])
    assert reopened["status"] == "todo"
    assert reopened["completed_by"] is None
    assert reopened["completed_at"] is None

    with pytest.raises(ValidationError):
        db.update_item(db_path, task["id"], status="doing")

    fridge = db.create_item(db_path, kind="fridge", title="酸奶")
    assert db.update_item(db_path, fridge["id"], status="done")["status"] == "todo"


def test_clear_done_only_removes_done_tasks(db_path: Path) -> None:
    todo = db.create_item(db_path, kind="task", title="未完成")
    done = db.create_item(db_path, kind="task", title="已完成")
    db.update_item(db_path, done["id"], status="done")
    fridge = db.create_item(db_path, kind="fridge", title="牛奶")

    deleted = db.clear_done(db_path)

    assert deleted == 1
    assert {i["id"] for i in db.list_items(db_path)} == {todo["id"], fridge["id"]}


def test_update_item_rejects_unknown_actor_on_done(db_path: Path) -> None:
    task = db.create_item(db_path, kind="task", title="倒垃圾")
    with pytest.raises(ValidationError):
        db.update_item(db_path, task["id"], status="done", actor_id=999)


def test_delete_member_only_counts_assigned_items(db_path: Path) -> None:
    alice = db.create_member(db_path, "小明")
    only_creator = db.create_item(db_path, kind="task", title="只创建", created_by=alice["id"])
    assigned = db.create_item(db_path, kind="task", title="负责的", assignee_id=alice["id"])

    unassigned = db.delete_member(db_path, alice["id"])

    assert unassigned == 1
    items = {i["id"]: i for i in db.list_items(db_path)}
    assert items[only_creator["id"]]["created_by"] is None
    assert items[assigned["id"]]["assignee_id"] is None


def test_get_state_returns_today_members_and_items(db_path: Path) -> None:
    member = db.create_member(db_path, "小明")
    item = db.create_item(db_path, kind="task", title="交物业费", assignee_id=member["id"])

    state = db.get_state(db_path)

    assert state["today"] == db.today_cst()
    assert [m["id"] for m in state["members"]] == [member["id"]]
    assert [i["id"] for i in state["items"]] == [item["id"]]
