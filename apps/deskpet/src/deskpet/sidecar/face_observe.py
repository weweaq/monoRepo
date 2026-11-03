"""face_observe sidecar：抓摄像头帧，借 face_console 的 /api/recognize 产出 /observe。

独立进程，只需标准库 + cv2（本机用 base conda 的 python 跑）。
不 import deepface、不碰人脸库：识别与登记都在 GenericAgent/face_console。
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

logger = logging.getLogger("deskpet.face_observe")

UNKNOWN = "unknown"
_ERROR_LOG_INTERVAL_SECONDS = 300


def load_config(path: Path) -> dict[str, Any]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg.setdefault("camera_index", 0)
    cfg.setdefault("capture_width", 480)
    cfg.setdefault("interval_seconds", 1.5)
    cfg.setdefault("console_url", "http://127.0.0.1:7861")
    cfg.setdefault("threshold", 0.68)
    cfg.setdefault("observe_port", 8124)
    cfg.setdefault("jpeg_quality", 85)
    cfg.setdefault("presence_hold_seconds", 3.0)
    cfg.setdefault("identity_map", {})
    return cfg


def pick_face(faces: list[dict[str, Any]]) -> dict[str, Any] | None:
    """取面积最大的人脸；MVP 不做多人脸身份合成。"""
    best: dict[str, Any] | None = None
    best_area = -1
    for face in faces:
        box = face.get("box") or {}
        area = int(box.get("w") or 0) * int(box.get("h") or 0)
        if area > best_area:
            best, best_area = face, area
    return best


def snapshot_from_response(
    response: dict[str, Any],
    identity_map: dict[str, str],
    now_ms: int,
) -> dict[str, Any]:
    faces = response.get("faces") or []
    face = pick_face(faces)
    if face is None:
        return {"present": False, "identity": None, "confidence": 0.0, "faces": 0, "ts_ms": now_ms}

    name = str(face.get("name") or "")
    mapped = identity_map.get(name) if face.get("is_known") else None
    distance = float(face.get("distance") or 1.0)
    confidence = round(max(0.0, min(1.0, 1.0 - distance)), 3) if mapped else 0.0
    return {
        "present": True,
        "identity": mapped or UNKNOWN,
        "confidence": confidence,
        "faces": len(faces),
        "ts_ms": now_ms,
    }


def apply_presence_hold(
    snapshot: dict[str, Any],
    last_present: dict[str, Any] | None,
    last_present_ms: int,
    hold_ms: int,
) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
    """单帧漏检时沿用最近一次「有人」结果，避免桌宠的去抖被逐帧闪断卡住。"""
    if snapshot["present"]:
        return snapshot, snapshot, snapshot["ts_ms"]
    if last_present is not None and snapshot["ts_ms"] - last_present_ms <= hold_ms:
        held = dict(last_present)
        held["ts_ms"] = snapshot["ts_ms"]
        return held, last_present, last_present_ms
    return snapshot, None, last_present_ms


class FrameSource:
    def __init__(self, index: int, width: int, quality: int) -> None:
        self._index = index
        self._width = width
        self._quality = quality
        self._cap: Any = None

    def _open(self) -> Any:
        import cv2

        cap = cv2.VideoCapture(self._index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap.release()
            return None
        return cap

    def grab_data_url(self) -> str | None:
        import cv2

        if self._cap is None:
            self._cap = self._open()
            if self._cap is None:
                return None
        ok, frame = self._cap.read()
        if not ok or frame is None:
            self._cap.release()
            self._cap = None
            return None
        height, width = frame.shape[:2]
        if width > self._width:
            scale = self._width / width
            frame = cv2.resize(frame, (self._width, int(height * scale)))
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
        if not ok:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


class ConsoleClient:
    def __init__(self, base_url: str, threshold: float, timeout_seconds: float = 30.0) -> None:
        self._url = base_url.rstrip("/") + "/api/recognize"
        self._threshold = threshold
        self._timeout = timeout_seconds

    def recognize(self, data_url: str) -> dict[str, Any] | None:
        body = json.dumps({"image": data_url, "threshold": self._threshold, "demography": False}).encode("utf-8")
        request = urllib.request.Request(
            self._url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            if getattr(response, "status", 200) != 200:
                return None
            return json.loads(response.read().decode("utf-8"))


class Observer:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self._cfg = cfg
        self._frames = FrameSource(int(cfg["camera_index"]), int(cfg["capture_width"]), int(cfg["jpeg_quality"]))
        self._console = ConsoleClient(str(cfg["console_url"]), float(cfg["threshold"]))
        self._identity_map = {str(k): str(v) for k, v in (cfg.get("identity_map") or {}).items()}
        self._hold_ms = int(float(cfg["presence_hold_seconds"]) * 1000)
        self._last_present: dict[str, Any] | None = None
        self._last_present_ms = 0
        self._lock = threading.Lock()
        self._snapshot: dict[str, Any] | None = None
        self._camera_ok = False
        self._console_ok = False
        self._error_logged_at: dict[str, float] = {}

    def snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            return self._snapshot

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {"ok": True, "camera": self._camera_ok, "console": self._console_ok}

    def _warn(self, key: str, message: str) -> None:
        now = time.time()
        if now - self._error_logged_at.get(key, 0.0) >= _ERROR_LOG_INTERVAL_SECONDS:
            self._error_logged_at[key] = now
            logger.warning(message)

    def _set_snapshot(self, snapshot: dict[str, Any] | None) -> None:
        with self._lock:
            self._snapshot = snapshot

    def _tick(self) -> None:
        data_url = self._frames.grab_data_url()
        with self._lock:
            self._camera_ok = data_url is not None
        if data_url is None:
            self._warn("camera", "deskpet.face_observe: camera unavailable")
            self._set_snapshot(None)
            return
        try:
            response = self._console.recognize(data_url)
        except Exception as exc:
            with self._lock:
                self._console_ok = False
            self._warn("console", f"deskpet.face_observe: face_console unavailable: {type(exc).__name__}")
            self._set_snapshot(None)
            return
        if response is None:
            with self._lock:
                self._console_ok = False
            self._warn("console", "deskpet.face_observe: face_console returned non-200")
            self._set_snapshot(None)
            return
        with self._lock:
            self._console_ok = True
        snapshot, self._last_present, self._last_present_ms = apply_presence_hold(
            snapshot_from_response(response, self._identity_map, int(time.time() * 1000)),
            self._last_present,
            self._last_present_ms,
            self._hold_ms,
        )
        self._set_snapshot(snapshot)
        logger.info(
            "deskpet.face_observe: present=%s identity=%s faces=%s",
            snapshot["present"],
            snapshot["identity"],
            snapshot["faces"],
        )

    def run(self) -> None:
        interval = float(self._cfg["interval_seconds"])
        while True:
            started = time.monotonic()
            self._tick()
            time.sleep(max(0.2, interval - (time.monotonic() - started)))


class Handler(BaseHTTPRequestHandler):
    observer: Observer

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send(200, self.observer.health())
            return
        if path == "/observe":
            snapshot = self.observer.snapshot()
            if snapshot is None:
                self._send(503, {"error": "no observation yet"})
            else:
                self._send(200, snapshot)
            return
        self._send(404, {"error": "not found"})

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="deskpet face observe sidecar")
    parser.add_argument("--config", required=True, help="sidecar JSON 配置路径")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_config(Path(args.config))
    observer = Observer(cfg)
    Handler.observer = observer
    server = ThreadingHTTPServer(("127.0.0.1", int(cfg["observe_port"])), Handler)
    threading.Thread(target=observer.run, daemon=True).start()
    logger.info(
        "deskpet.face_observe: listening on http://127.0.0.1:%s/observe (console=%s)",
        cfg["observe_port"],
        cfg["console_url"],
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
