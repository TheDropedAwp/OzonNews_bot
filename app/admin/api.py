from __future__ import annotations

from time import perf_counter
from typing import Any

import httpx
from loguru import logger


class BotApi:
    def __init__(self, token: str) -> None:
        self.base_url = f"https://api.telegram.org/bot{token}"

    async def call(self, method: str, payload: dict[str, Any], timeout: float = 10) -> Any:
        """Call Telegram with a bounded timeout appropriate for the operation."""
        started = perf_counter()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
                response = await client.post(f"{self.base_url}/{method}", json=payload)
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPError as error:
            logger.warning(
                "Telegram API request failed: method={} timeout={}s duration_ms={} error={}",
                method, timeout, int((perf_counter() - started) * 1000), type(error).__name__,
            )
            raise
        if not body.get("ok"):
            logger.warning(
                "Telegram API returned an error: method={} duration_ms={} error_code={} description={}",
                method, int((perf_counter() - started) * 1000), body.get("error_code"), str(body.get("description", ""))[:300],
            )
            raise RuntimeError(f"Telegram API {method} failed: {body.get('description', 'unknown error')}")
        return body["result"]

    async def send(self, chat_id: int, text: str, markup: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self.call("sendMessage", {"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML", "reply_markup": markup, "disable_web_page_preview": True})

    async def edit(self, chat_id: int, message_id: int, text: str, markup: dict[str, Any] | None = None) -> None:
        await self.call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text[:4096], "parse_mode": "HTML", "reply_markup": markup, "disable_web_page_preview": True})

    async def answer(self, callback_id: str, text: str | None = None, alert: bool = False) -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_id}
        if text: payload.update(text=text[:200], show_alert=alert)
        await self.call("answerCallbackQuery", payload)

    async def updates(self, offset: int, allowed_updates: list[str]) -> list[dict[str, Any]]:
        # Telegram can hold a long-poll request for 25 seconds, so this one
        # needs a longer timeout than ordinary notifications.
        result = await self.call("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": allowed_updates}, timeout=35)
        return list(result)

    @staticmethod
    def keyboard(rows: list[list[tuple[str, str] | tuple[str, str, str]]]) -> dict[str, Any]:
        keyboard: list[list[dict[str, str]]] = []
        for row in rows:
            buttons = []
            for item in row:
                if len(item) == 3: buttons.append({"text": item[0], item[2]: item[1]})
                else: buttons.append({"text": item[0], "callback_data": item[1]})
            keyboard.append(buttons)
        return {"inline_keyboard": keyboard}
