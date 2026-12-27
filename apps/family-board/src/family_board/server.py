"""HTTP server for family-board: stdlib ThreadingHTTPServer + JSON API + static frontend."""

from __future__ import annotations

import argparse
import json
import socket
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import db
from .db import ConflictError, NotFoundError, ValidationError
from .domain import due_info, expiry_info, fridge_summary
from .logger import JsonlLogger

APP_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = APP_DIR / "data" / "family_board.db"
PUBLIC_DIR = APP_DIR / "public"
DEFAULT_PORT = 8130
MAX_BODY_BYTES = 64 * 1024
MAX_DRAIN_BYTES = 1024 * 1024

_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

_PATCH_MEMBER_KEYS = ("name", "color")
_PATCH_ITEM_KEYS = (
    "title",
    "note",
    "assignee_id",
    "due_date",
    "expires_on",
    "status",
    "actor_id",
)
_VOICE_SPEAK_LOCK = threading.Lock()


def _enrich_item(item: dict, today: str | None = None) -> dict:
    day = today or db.today_cst()
    if item["kind"] == "fridge":
        item["expiry"] = expiry_info(item["expires_on"], day)
    else:
        item["due"] = due_info(item["due_date"], day)
    return item


def build_state(db_path: str | Path) -> dict:
    state = db.get_state(db_path)
    today = state["today"]
    state["items"] = [_enrich_item(item, today) for item in state["items"]]
    state["summary"] = fridge_summary(state["items"], today)
    return state


def _parse_id(raw: str) -> int:
    if not raw or not raw.isascii() or not raw.isdecimal():
        raise NotFoundError("接口不存在")
    return int(raw)


def _lan_ip() -> str:
    # Probe the default-route NIC IP without sending any real traffic.
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
        finally:
            sock.close()
    except OSError:
        return "127.0.0.1"


class FamilyBoardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        db_path: Path,
        logger: JsonlLogger,
    ) -> None:
        self.db_path = db_path
        self.logger = logger
        super().__init__(server_address, handler_cls)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    server: FamilyBoardServer

    def log_message(self, fmt: str, *args: Any) -> None:
        # Request logging goes through JsonlLogger; silence stderr access log.
        return

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        self._raw_body = b""
        if not self._prepare_body():
            return
        try:
            status = self._route(method, path)
        except ValidationError as exc:
            self.server.logger.log(
                "WARNING",
                "server",
                "请求校验失败",
                context={"method": method, "path": self.path, "error": str(exc)},
            )
            self._safe_send_json({"error": str(exc)}, 400)
            return
        except NotFoundError as exc:
            self._safe_send_json({"error": str(exc)}, 404)
            return
        except ConflictError as exc:
            self._safe_send_json({"error": str(exc)}, 409)
            return
        except Exception as exc:
            self.server.logger.log(
                "ERROR",
                "server",
                "处理请求失败",
                context={"method": method, "path": self.path},
                error_type=type(exc).__name__,
                stack_trace=traceback.format_exc(),
            )
            self._safe_send_json({"error": "服务器内部错误"}, 500)
            return
        if method != "GET":
            self.server.logger.log("INFO", "server", f"{method} {path}", context={"status": status})

    def _route(self, method: str, path: str) -> int:
        if method == "GET":
            return self._route_get(path)
        if method == "POST":
            return self._route_post(path)
        if method == "PATCH":
            return self._route_patch(path)
        if method == "DELETE":
            return self._route_delete(path)
        raise NotFoundError("不支持的请求方法")

    def _route_get(self, path: str) -> int:
        if path == "/api/health":
            self._send_json({"ok": True})
            return 200
        if path == "/api/state":
            self._send_json(build_state(self.server.db_path))
            return 200
        if path == "/api/voice/summary":
            from . import voice

            text = voice.build_voice_summary(build_state(self.server.db_path))
            self._send_json({"text": text, "chars": len(text), "max_chars": voice.MAX_SPEAK_CHARS})
            return 200
        if path in _STATIC_FILES:
            self._serve_static(path)
            return 200
        raise NotFoundError("接口不存在")

    def _route_post(self, path: str) -> int:
        if path == "/api/members":
            data = self._read_json()
            member = db.create_member(self.server.db_path, data.get("name"), data.get("color"))
            self._send_json({"member": member}, 201)
            return 201
        if path == "/api/items":
            data = self._read_json()
            item = db.create_item(
                self.server.db_path,
                kind=data.get("kind"),
                title=data.get("title"),
                note=data.get("note", ""),
                assignee_id=data.get("assignee_id"),
                created_by=data.get("created_by"),
                due_date=data.get("due_date"),
                expires_on=data.get("expires_on"),
            )
            self._send_json({"item": _enrich_item(item)}, 201)
            return 201
        if path == "/api/voice/speak":
            from . import voice

            data = self._read_json()
            raw_text = data.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ValidationError("请先输入要播报的文字")
            text = raw_text.strip()
            if len(text) > voice.MAX_SPEAK_CHARS:
                raise ValidationError(f"播报文字不能超过 {voice.MAX_SPEAK_CHARS} 字")
            try:
                with _VOICE_SPEAK_LOCK:
                    voice.speak_text(text)
            except voice.VoiceError as exc:
                self.server.logger.log(
                    "WARNING",
                    "voice",
                    "小度语音播报失败",
                    context={"error": str(exc)[:300]},
                )
                self._send_json({"error": str(exc)}, 502)
                return 502
            self._send_json({"ok": True, "chars": len(text)}, 200)
            return 200
        raise NotFoundError("接口不存在")

    def _route_patch(self, path: str) -> int:
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "members":
            member_id = _parse_id(parts[2])
            data = self._read_json()
            kwargs = {key: data[key] for key in _PATCH_MEMBER_KEYS if key in data}
            member = db.update_member(self.server.db_path, member_id, **kwargs)
            self._send_json({"member": member})
            return 200
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "items":
            item_id = _parse_id(parts[2])
            data = self._read_json()
            kwargs = {key: data[key] for key in _PATCH_ITEM_KEYS if key in data}
            item = db.update_item(self.server.db_path, item_id, **kwargs)
            self._send_json({"item": _enrich_item(item)})
            return 200
        raise NotFoundError("接口不存在")

    def _route_delete(self, path: str) -> int:
        if path == "/api/items/done":
            deleted = db.clear_done(self.server.db_path)
            self._send_json({"deleted": deleted})
            return 200
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "members":
            member_id = _parse_id(parts[2])
            unassigned = db.delete_member(self.server.db_path, member_id)
            self._send_json({"ok": True, "unassigned": unassigned})
            return 200
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "items":
            item_id = _parse_id(parts[2])
            db.delete_item(self.server.db_path, item_id)
            self._send_json({"ok": True})
            return 200
        raise NotFoundError("接口不存在")

    def _prepare_body(self) -> bool:
        # Read the whole body up front so early 4xx responses never leave unread
        # bytes on a keep-alive connection. When the body cannot be consumed
        # safely, close the connection and say so in the response.
        raw_encodings = self.headers.get_all("Transfer-Encoding") or []
        transfer_encodings = [value.strip() for value in raw_encodings if value.strip()]
        if transfer_encodings:
            self.close_connection = True
            self._safe_send_json({"error": "不支持的传输编码"}, 400)
            return False
        content_lengths = self.headers.get_all("Content-Length") or []
        if len(content_lengths) > 1:
            self.close_connection = True
            self._safe_send_json({"error": "请求长度不合法"}, 400)
            return False
        raw_length = content_lengths[0].strip() if content_lengths else ""
        if content_lengths and (not raw_length or not raw_length.isascii() or not raw_length.isdecimal()):
            self.close_connection = True
            self._safe_send_json({"error": "请求长度不合法"}, 400)
            return False
        length = int(raw_length) if raw_length else 0
        if length > MAX_BODY_BYTES:
            if length <= MAX_DRAIN_BYTES:
                self._discard_body(length)
            self.close_connection = True
            self._safe_send_json({"error": f"请求内容过大（上限 {MAX_BODY_BYTES} 字节）"}, 400)
            return False
        if length:
            try:
                self._raw_body = self.rfile.read(length)
            except OSError:
                self.close_connection = True
                return False
        return True

    def _discard_body(self, length: int) -> None:
        remaining = length
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass

    def _read_json(self) -> dict:
        raw = self._raw_body or b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValidationError("请求内容不是合法的 JSON") from exc
        if not isinstance(data, dict):
            raise ValidationError("请求内容必须是 JSON 对象")
        return data

    def _serve_static(self, path: str) -> None:
        filename, content_type = _STATIC_FILES[path]
        file_path = PUBLIC_DIR / filename
        if not file_path.is_file():
            self._send_json({"error": "页面文件不存在"}, 404)
            return
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj: Any, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _safe_send_json(self, obj: Any, code: int) -> None:
        try:
            self._send_json(obj, code)
        except OSError:
            pass


def make_server(
    db_path: str | Path,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    logger: JsonlLogger | None = None,
) -> FamilyBoardServer:
    db.init_db(db_path)
    log = logger if logger is not None else JsonlLogger()
    return FamilyBoardServer((host, port), Handler, db_path=Path(db_path), logger=log)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="家庭共用看板（成员待办 + 冰箱食材保质期）")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0 允许局域网访问")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口，默认 8130")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="SQLite 数据库路径")
    parser.add_argument("--log-dir", default=None, help="日志根目录，默认 apps/family-board/logs")
    args = parser.parse_args(argv)

    logger = JsonlLogger(log_dir=args.log_dir)
    httpd = make_server(args.db, host=args.host, port=args.port, logger=logger)
    port = httpd.server_address[1]
    local_url = f"http://127.0.0.1:{port}/"
    context = {"bind": f"{args.host}:{port}", "db": str(args.db), "local_url": local_url}
    if args.host == "0.0.0.0":
        lan_url = f"http://{_lan_ip()}:{port}/"
        context["lan_url"] = lan_url
        message = f"家庭看板已启动：本机 {local_url} ，局域网 {lan_url}"
    else:
        message = f"家庭看板已启动：本机 {local_url}"
    logger.log("INFO", "main", message, context=context)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.log("INFO", "main", "收到中断信号，服务停止")
    finally:
        httpd.server_close()
