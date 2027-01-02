"""Helpers for multimodal message content.

Graph state/checkpoints keep only local image paths (``image_path`` blocks), never
base64.  Before an LLM call, the newest ``HumanMessage``'s local images are expanded
to OpenAI-compatible ``image_url`` data URIs; older rounds are reduced to text
placeholders so image bytes are not re-sent on every subsequent turn.  Logging and
deterministic summaries use :func:`content_text`, which never exposes image bytes.
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any, Final

LOCAL_IMAGE_BLOCK_TYPE: Final = "image_path"

_MIME_BY_EXT: Final = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_EXT_BY_MIME: Final = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def guess_image_mime(path: str | Path) -> str:
    """Return an image MIME type for ``path``, defaulting to image/jpeg."""
    suffix = Path(path).suffix.lower()
    if suffix in _MIME_BY_EXT:
        return _MIME_BY_EXT[suffix]
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "image/jpeg"


def guess_image_suffix(mime: str | None) -> str:
    """Return a safe file suffix for an image MIME type."""
    return _EXT_BY_MIME.get((mime or "").strip().lower(), ".jpg")


def make_local_image_block(path: str, mime: str | None = None) -> dict[str, str]:
    """Create the internal, checkpoint-safe content block for a local image."""
    resolved = str(Path(path).resolve())
    return {
        "type": LOCAL_IMAGE_BLOCK_TYPE,
        "path": resolved,
        "mime": mime or guess_image_mime(resolved),
    }


def make_user_content(text: str, image_paths: list[str] | None = None) -> str | list[dict[str, Any]]:
    """Build content for a user turn: plain text, or text + local image path blocks."""
    if not image_paths:
        return text
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
    blocks.extend(make_local_image_block(path) for path in image_paths)
    return blocks


def content_text(content: Any) -> str:
    """Flatten message content to text without base64/image bytes.

    Used by RAG queries, summaries, prompt cache keys and log serialization.  Image
    blocks are represented by ``[图片]`` so text-only consumers stay small and safe.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if not isinstance(block, dict):
                parts.append(str(block))
                continue
            btype = str(block.get("type") or "").lower()
            if btype in {LOCAL_IMAGE_BLOCK_TYPE, "image", "image_url"}:
                parts.append("[图片]")
            else:
                value = block.get("text")
                if value is None:
                    value = block.get("content")
                parts.append(str(value or ""))
        return "\n".join(part for part in parts if part)
    return str(content or "")


def content_image_paths(content: Any) -> list[str]:
    """Return local image paths referenced by a message content block list."""
    if not isinstance(content, list):
        return []
    paths: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "").lower() != LOCAL_IMAGE_BLOCK_TYPE:
            continue
        path = block.get("path")
        if isinstance(path, str) and path:
            paths.append(path)
    return paths


def _image_data_uri(block: dict[str, Any]) -> str | None:
    path = str(block.get("path") or "")
    if not path:
        return None
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    mime = str(block.get("mime") or guess_image_mime(path))
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def render_content_for_model(content: Any, *, keep_images: bool) -> Any:
    """Convert internal image blocks into provider-ready blocks or text placeholders."""
    if isinstance(content, str) or not isinstance(content, list):
        return content
    rendered: list[Any] = []
    for block in content:
        if not isinstance(block, dict):
            rendered.append(block)
            continue
        btype = str(block.get("type") or "").lower()
        if btype == LOCAL_IMAGE_BLOCK_TYPE:
            path = str(block.get("path") or "")
            if keep_images:
                uri = _image_data_uri(block)
                if uri:
                    rendered.append({"type": "image_url", "image_url": {"url": uri}})
                else:
                    rendered.append({"type": "text", "text": f"[图片读取失败: {path}]"})
            else:
                rendered.append({"type": "text", "text": f"[历史图片已省略: {path}]"})
            continue
        if btype in {"image", "image_url"}:
            if keep_images:
                rendered.append(dict(block))
            else:
                rendered.append({"type": "text", "text": "[历史图片已省略]"})
            continue
        rendered.append(block)
    return rendered


def render_messages_for_model(messages: list[Any]) -> list[Any]:
    """Return model-ready copies: only the newest HumanMessage keeps real images."""
    last_human = -1
    for idx in range(len(messages) - 1, -1, -1):
        if getattr(messages[idx], "type", "") == "human":
            last_human = idx
            break
    out: list[Any] = []
    for idx, msg in enumerate(messages):
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            new_content = render_content_for_model(content, keep_images=idx == last_human)
            if hasattr(msg, "model_copy"):
                msg = msg.model_copy(update={"content": new_content})
        out.append(msg)
    return out
