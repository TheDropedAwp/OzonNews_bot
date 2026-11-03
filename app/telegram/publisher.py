from __future__ import annotations

import httpx
from pathlib import Path
from tenacity import retry, stop_after_attempt, wait_exponential


class TelegramPublisher:
    def __init__(self, token: str) -> None: self.token = token

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
    async def publish(self, channel_id: str, text: str, image_path: str | None = None) -> int:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        message_ids: list[int] = []
        remaining_chunks = split_telegram_text(text)
        async with httpx.AsyncClient(timeout=20) as client:
            if image_path and Path(image_path).is_file():
                caption_chunks = split_telegram_text(text, limit=1024)
                with Path(image_path).open("rb") as image:
                    response = await client.post(
                        f"https://api.telegram.org/bot{self.token}/sendPhoto",
                        data={"chat_id": channel_id, "caption": caption_chunks[0]},
                        files={"photo": (Path(image_path).name, image, "image/png")},
                    )
                    response.raise_for_status()
                    body = response.json()
                    if not body.get("ok"): raise RuntimeError(str(body))
                    message_ids.append(int(body["result"]["message_id"]))
                remaining_chunks = caption_chunks[1:]
            for chunk in remaining_chunks:
                response = await client.post(url, json={"chat_id": channel_id, "text": chunk})
                response.raise_for_status()
                body = response.json()
                if not body.get("ok"): raise RuntimeError(str(body))
                message_ids.append(int(body["result"]["message_id"]))
        return message_ids[0]


def split_telegram_text(text: str, limit: int = 4096) -> list[str]:
    """Keep every character while splitting long Bot API messages at readable boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        boundary = max(remaining.rfind("\n\n", 0, limit), remaining.rfind("\n", 0, limit), remaining.rfind(" ", 0, limit))
        if boundary <= 0: boundary = limit
        chunks.append(remaining[:boundary].rstrip())
        remaining = remaining[boundary:].lstrip()
    if remaining: chunks.append(remaining)
    return chunks
