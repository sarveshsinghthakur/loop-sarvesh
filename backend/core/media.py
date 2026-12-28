"""Image & attachment helpers shared by the CLI and the agent tools.

Only metadata is ever persisted; image bytes are base64-encoded on demand for
vision-capable model requests and never written to the database.
"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any

IMAGE_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

# Keep requests bounded — most vision APIs cap inline images around 5–20 MB.
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def sniff_image_mime(path: Path | str, head: bytes | None = None) -> str | None:
    """Return the image MIME type from magic bytes or extension, else ``None``."""
    p = Path(path)
    if head is None:
        try:
            with open(p, "rb") as fh:
                head = fh.read(16)
        except OSError:
            head = b""
    if head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a") or head.startswith(b"GIF8"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    return IMAGE_EXT_MIME.get(p.suffix.lower())


def is_image_path(path: Path | str) -> bool:
    return sniff_image_mime(path) is not None


def encode_image(path: Path | str, *, max_bytes: int = MAX_IMAGE_BYTES) -> dict[str, Any] | None:
    """Read an image file into a vision content block ``{type, mime, data}``."""
    p = Path(path)
    mime = sniff_image_mime(p)
    if not mime:
        return None
    try:
        size = p.stat().st_size
    except OSError:
        return None
    if size > max_bytes:
        raise ValueError(f"Image {p.name} is too large ({size} bytes > {max_bytes} bytes)")
    data = p.read_bytes()
    return {
        "type": "image",
        "mime": mime,
        "data": base64.b64encode(data).decode("ascii"),
        "name": p.name,
        "size": size,
    }


def _looks_like_image(att: dict) -> bool:
    if att.get("type") == "image" and att.get("data"):
        return True
    if att.get("mime", "").startswith("image/") and att.get("data"):
        return True
    return False


def collect_images(attachments: list[dict] | None) -> tuple[list[dict], str]:
    """Split attachments into (image blocks, extra text) for the model turn.

    Accepts already-encoded blocks, path references, or raw text attachments.
    Returns images as ``[{"mime": ..., "data": <base64>}]`` plus a text suffix.
    """
    images: list[dict] = []
    extra: list[str] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        if _looks_like_image(att):
            images.append({"mime": att.get("mime") or "image/png", "data": att["data"]})
            continue
        if att.get("type") == "text" and att.get("text"):
            extra.append(f"### Attached file: {att.get('path') or att.get('name', 'file')}\n```\n{att['text']}\n```")
            continue
        if att.get("type") == "binary":
            extra.append(
                f"### Attached file: {att.get('path') or att.get('name', 'file')}\n"
                f"({att.get('mime') or 'application/octet-stream'} binary, {int(att.get('size') or 0):,} bytes — metadata only)"
            )
            continue
        if att.get("type") == "error":
            extra.append(f"### Attached file: {att.get('path') or att.get('name', 'file')}\n(could not be read: {att.get('error', 'unknown error')})")
            continue
        path = att.get("path") or att.get("file_path") or ""
        if path:
            try:
                block = attachment_block(path)
            except Exception as exc:  # noqa: BLE001
                extra.append(f"### Attached file: {path}\n(unreadable: {exc})")
                continue
            if block.get("type") == "image":
                images.append({"mime": block["mime"], "data": block["data"]})
            elif block.get("type") == "text":
                extra.append(f"### Attached file: {path}\n```\n{block['text']}\n```")
            else:
                extra.append(
                    f"### Attached file: {path}\n({block.get('mime')} binary, {block.get('size', 0):,} bytes — metadata only)"
                )
            continue
        if att.get("type") == "text" and att.get("text"):
            extra.append(f"### Attached file: {att.get('name', 'file')}\n```\n{att['text']}\n```")
    return images, "\n\n".join(extra)


def format_model_content(text: str, images: list[dict], api_format: str = "openai") -> str | list[dict]:
    """Build the provider-native user content for text + inline images."""
    if not images:
        return text
    if api_format == "anthropic":
        parts: list[dict] = []
        for img in images:
            parts.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": img.get("mime", "image/png"), "data": img["data"]},
                }
            )
        if text:
            parts.append({"type": "text", "text": text})
        return parts
    if api_format == "gemini":
        parts = [{"text": text}] if text else []
        for img in images:
            parts.append({"inlineData": {"mimeType": img.get("mime", "image/png"), "data": img["data"]}})
        return parts
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    for img in images:
        parts.append({"type": "image_url", "image_url": {"url": f"data:{img.get('mime', 'image/png')};base64,{img['data']}"}})
    return parts


def attachment_meta(attachments: list[dict] | None) -> list[dict]:
    """Metadata safe to persist in the database (never base64 payloads)."""
    out: list[dict] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        meta = {
            "type": att.get("type", "file"),
            "name": att.get("name", ""),
            "mime": att.get("mime", ""),
            "size": att.get("size", 0),
        }
        if att.get("path"):
            meta["path"] = att["path"]
        out.append(meta)
    return out


def prepare_attachments(paths: list[str] | None, *, max_text: int = 4000) -> list[dict]:
    """Turn local file paths into attachment blocks for ``AgentEngine.run``.

    Images are base64-encoded once here so the model request can carry them as
    native image parts; other files come through as text blocks or metadata.
    """
    out: list[dict] = []
    for raw in paths or []:
        p = Path(raw)
        try:
            block = attachment_block(p, max_text=max_text)
        except Exception as exc:  # noqa: BLE001 - never break sending because of one file
            out.append({"type": "error", "path": str(p), "name": p.name, "error": str(exc)})
            continue
        block.setdefault("path", str(p))
        block.setdefault("name", p.name)
        out.append(block)
    return out


def describe_attachments(blocks: list[dict] | None, *, max_text: int = 4000) -> str:
    """Short transcript representation of attachments (images shown as a badge line)."""
    chunks: list[str] = []
    for b in blocks or []:
        kind = b.get("type")
        name = b.get("name") or Path(str(b.get("path", ""))).name
        if kind == "image":
            size = int(b.get("size") or 0)
            chunks.append(f"🖼 *image attached:* `{name}` ({b.get('mime', 'image')}, {size:,} bytes)")
        elif kind == "text":
            body = str(b.get("text", ""))
            if len(body) > max_text:
                body = body[:max_text] + "\n… [truncated]"
            chunks.append(f"### Attached file: {b.get('path') or name}\n```\n{body}\n```")
        elif kind == "binary":
            chunks.append(f"📎 *binary attached:* `{name}` ({b.get('mime', 'application/octet-stream')}, {int(b.get('size') or 0):,} bytes — metadata only)")
        else:
            chunks.append(f"⚠ could not read attachment `{name}`: {b.get('error', 'unknown error')}")
    return "\n\n".join(chunks)


def attachment_block(path: Path | str, *, max_text: int = 20000) -> dict[str, Any]:
    """Prepare an attached file for the agent turn.

    Images become ``{type: image, mime, data}`` blocks; text-ish files are
    embedded as fenced blocks; other binaries yield a metadata note.
    """
    p = Path(path)
    img = sniff_image_mime(p)
    if img:
        block = encode_image(p)
        assert block is not None
        return block
    size = p.stat().st_size
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    try:
        body = p.read_text(encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, OSError):
        return {
            "type": "binary",
            "name": p.name,
            "size": size,
            "mime": mime,
            "path": str(p),
        }
    if len(body) > max_text:
        body = body[:max_text] + "\n… [truncated]"
    return {"type": "text", "name": p.name, "size": size, "text": body, "path": str(p)}
