"""SQLite storage for family-board: members, items, schema migration, validation."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .domain import parse_iso_date

SCHEMA_VERSION = 1
MAX_NAME_LEN = 20
MAX_TITLE_LEN = 100
MAX_NOTE_LEN = 500
PALETTE = [
    "#e07a5f",
    "#3d8f7a",
    "#d9a441",
    "#6c7bc4",
    "#c96a9b",
    "#4a90a4",
    "#9a7b4f",
    "#7a8b5b",
]

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_UNSET = object()

try:
    from zoneinfo import ZoneInfo

    _CST = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - Windows without tzdata
    _CST = timezone(timedelta(hours=8))


class BoardError(Exception):
    """Base class for board errors mapped to HTTP status codes."""


class ValidationError(BoardError):
    """Bad input from the caller."""


class NotFoundError(BoardError):
    """Referenced member/item does not exist."""


class ConflictError(BoardError):
    """Unique constraint violation (e.g. duplicate member name)."""


def today_cst() -> str:
    return datetime.now(_CST).strftime("%Y-%m-%d")


def now_cst_text() -> str:
    return datetime.now(_CST).strftime("%Y-%m-%d %H:%M:%S")


_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    color TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours'))
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('task', 'fridge')),
    title TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo', 'done')),
    assignee_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    due_date TEXT,
    expires_on TEXT,
    completed_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    completed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','+8 hours'))
);
"""


def _migrate_v1(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_V1)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        _migrate_v1(conn)


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _ensure_schema(conn)
    return conn


def init_db(db_path: str | Path) -> None:
    conn = connect(db_path)
    conn.close()


def _clean_text(value: Any, *, field: str, max_len: int, required: bool) -> str:
    if value is None:
        if required:
            raise ValidationError(f"{field}不能为空")
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field}必须是文本")
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field}不能为空")
    if len(text) > max_len:
        raise ValidationError(f"{field}不能超过 {max_len} 个字符")
    return text


def _clean_color(color: Any) -> str:
    if not isinstance(color, str) or not _COLOR_RE.fullmatch(color.strip()):
        raise ValidationError("颜色必须是 #RRGGBB 格式")
    return color.strip().lower()


def _pick_color(used: set[str]) -> str:
    for color in PALETTE:
        if color not in used:
            return color
    return PALETTE[len(used) % len(PALETTE)]


def _clean_date(value: Any, *, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{field}必须是 YYYY-MM-DD 格式")
    try:
        parse_iso_date(value, field=field)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return value


def _check_member_ref(conn: sqlite3.Connection, value: Any, *, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field}必须是成员编号")
    row = conn.execute("SELECT id FROM members WHERE id = ?", (value,)).fetchone()
    if row is None:
        raise ValidationError(f"{field}对应的成员不存在")
    return value


def _now_sql() -> str:
    return "datetime('now','+8 hours')"


def list_members(db_path: str | Path) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM members ORDER BY id").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def create_member(db_path: str | Path, name: Any, color: Any = None) -> dict:
    clean_name = _clean_text(name, field="成员名字", max_len=MAX_NAME_LEN, required=True)
    conn = connect(db_path)
    try:
        if color is None or color == "":
            used = {row["color"] for row in conn.execute("SELECT color FROM members")}
            clean_color = _pick_color(used)
        else:
            clean_color = _clean_color(color)
        now = _now_sql()
        try:
            cur = conn.execute(
                f"INSERT INTO members(name, color, created_at, updated_at) VALUES(?, ?, {now}, {now})",
                (clean_name, clean_color),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("成员名字已存在") from exc
        conn.commit()
        row = conn.execute("SELECT * FROM members WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def update_member(
    db_path: str | Path,
    member_id: int,
    *,
    name: Any = _UNSET,
    color: Any = _UNSET,
) -> dict:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        if row is None:
            raise NotFoundError("成员不存在")
        updates: list[str] = []
        params: list[Any] = []
        if name is not _UNSET:
            updates.append("name = ?")
            params.append(_clean_text(name, field="成员名字", max_len=MAX_NAME_LEN, required=True))
        if color is not _UNSET:
            updates.append("color = ?")
            params.append(_clean_color(color))
        if not updates:
            return dict(row)
        updates.append("updated_at = datetime('now','+8 hours')")
        params.append(member_id)
        try:
            conn.execute(f"UPDATE members SET {', '.join(updates)} WHERE id = ?", params)
        except sqlite3.IntegrityError as exc:
            raise ConflictError("成员名字已存在") from exc
        conn.commit()
        row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def delete_member(db_path: str | Path, member_id: int) -> int:
    """Delete a member and null their references on items; return count of unassigned items."""
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT id FROM members WHERE id = ?", (member_id,)).fetchone()
        if row is None:
            raise NotFoundError("成员不存在")
        count = conn.execute(
            "SELECT COUNT(*) FROM items WHERE assignee_id = ?", (member_id,)
        ).fetchone()[0]
        now = _now_sql()
        conn.execute(
            "UPDATE items SET "
            "assignee_id = CASE WHEN assignee_id = ? THEN NULL ELSE assignee_id END, "
            "created_by = CASE WHEN created_by = ? THEN NULL ELSE created_by END, "
            "completed_by = CASE WHEN completed_by = ? THEN NULL ELSE completed_by END, "
            f"updated_at = {now} "
            "WHERE assignee_id = ? OR created_by = ? OR completed_by = ?",
            (member_id, member_id, member_id, member_id, member_id, member_id),
        )
        conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
        conn.commit()
        return int(count)
    finally:
        conn.close()


def list_items(db_path: str | Path) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM items ORDER BY id").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def create_item(
    db_path: str | Path,
    *,
    kind: Any,
    title: Any,
    note: Any = "",
    assignee_id: Any = None,
    created_by: Any = None,
    due_date: Any = None,
    expires_on: Any = None,
) -> dict:
    if kind not in ("task", "fridge"):
        raise ValidationError("条目类型只能是 task 或 fridge")
    clean_title = _clean_text(title, field="标题", max_len=MAX_TITLE_LEN, required=True)
    clean_note = _clean_text(note, field="备注", max_len=MAX_NOTE_LEN, required=False)
    if kind == "task":
        clean_due = _clean_date(due_date, field="截止日期")
        clean_expires = None
    else:
        clean_due = None
        clean_expires = _clean_date(expires_on, field="到期日期")
    conn = connect(db_path)
    try:
        assignee = _check_member_ref(conn, assignee_id, field="负责人")
        creator = _check_member_ref(conn, created_by, field="创建人")
        now = _now_sql()
        cur = conn.execute(
            "INSERT INTO items(kind, title, note, status, assignee_id, created_by, due_date, expires_on, "
            f"created_at, updated_at) VALUES(?, ?, ?, 'todo', ?, ?, ?, ?, {now}, {now})",
            (kind, clean_title, clean_note, assignee, creator, clean_due, clean_expires),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM items WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def update_item(
    db_path: str | Path,
    item_id: int,
    *,
    title: Any = _UNSET,
    note: Any = _UNSET,
    assignee_id: Any = _UNSET,
    due_date: Any = _UNSET,
    expires_on: Any = _UNSET,
    status: Any = _UNSET,
    actor_id: Any = _UNSET,
) -> dict:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise NotFoundError("条目不存在")
        kind = row["kind"]
        updates: list[str] = []
        params: list[Any] = []
        if title is not _UNSET:
            updates.append("title = ?")
            params.append(_clean_text(title, field="标题", max_len=MAX_TITLE_LEN, required=True))
        if note is not _UNSET:
            updates.append("note = ?")
            params.append(_clean_text(note, field="备注", max_len=MAX_NOTE_LEN, required=False))
        if assignee_id is not _UNSET:
            updates.append("assignee_id = ?")
            params.append(_check_member_ref(conn, assignee_id, field="负责人"))
        if kind == "task" and due_date is not _UNSET:
            updates.append("due_date = ?")
            params.append(_clean_date(due_date, field="截止日期"))
        if kind == "fridge" and expires_on is not _UNSET:
            updates.append("expires_on = ?")
            params.append(_clean_date(expires_on, field="到期日期"))
        if status is not _UNSET:
            if status not in ("todo", "done"):
                raise ValidationError("状态只能是 todo 或 done")
            if kind == "task" and status != row["status"]:
                if status == "done":
                    actor = None if actor_id is _UNSET else _check_member_ref(conn, actor_id, field="完成人")
                    updates.append("status = 'done'")
                    updates.append("completed_by = ?")
                    params.append(actor)
                    updates.append("completed_at = datetime('now','+8 hours')")
                else:
                    updates.append("status = 'todo'")
                    updates.append("completed_by = NULL")
                    updates.append("completed_at = NULL")
        if not updates:
            return dict(row)
        updates.append("updated_at = datetime('now','+8 hours')")
        params.append(item_id)
        conn.execute(f"UPDATE items SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def delete_item(db_path: str | Path, item_id: int) -> None:
    conn = connect(db_path)
    try:
        cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        if cur.rowcount == 0:
            raise NotFoundError("条目不存在")
        conn.commit()
    finally:
        conn.close()


def clear_done(db_path: str | Path) -> int:
    conn = connect(db_path)
    try:
        cur = conn.execute("DELETE FROM items WHERE kind = 'task' AND status = 'done'")
        conn.commit()
        return int(cur.rowcount)
    finally:
        conn.close()


def get_state(db_path: str | Path) -> dict:
    return {
        "today": today_cst(),
        "members": list_members(db_path),
        "items": list_items(db_path),
    }
