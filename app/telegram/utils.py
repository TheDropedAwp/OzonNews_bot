from __future__ import annotations

from typing import Any


def media_type(message: Any) -> str | None:
    if not getattr(message, "media", None): return None
    if getattr(message, "photo", None): return "photo"
    if getattr(message, "video", None): return "video"
    return "media"


def message_url(channel: str, message_id: int) -> str:
    return f"https://t.me/{channel}/{message_id}"
