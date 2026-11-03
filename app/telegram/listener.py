from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select
from telethon import TelegramClient, events

from app.config import Settings, SourceConfig
from app.models.db import ManagedSource
from app.repositories.source_messages import add_source_message
from app.telegram.utils import media_type, message_url

MessageHandler = Callable[[Any, SourceConfig], Awaitable[None]]
ProgressHandler = Callable[[dict[str, object]], Awaitable[None]]


class TelegramListener:
    def __init__(self, settings: Settings, sources: list[SourceConfig], session_factory: Any) -> None:
        self.settings, self.sources, self.session_factory = settings, sources, session_factory
        self._by_username = {source.username.lower(): source for source in sources}
        self.client: TelegramClient | None = None

    async def active_sources(self) -> list[SourceConfig]:
        async with self.session_factory() as session:
            rows = list(await session.scalars(select(ManagedSource).where(ManagedSource.enabled.is_(True))))
        return [SourceConfig(username=row.username, priority=row.priority, type=row.source_type if row.source_type in {"official", "media", "community"} else "media") for row in rows]

    def _client(self) -> TelegramClient:
        if not self.settings.telegram_api_id or not self.settings.telegram_api_hash:
            raise RuntimeError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be configured")
        return TelegramClient(self.settings.telegram_session, self.settings.telegram_api_id, self.settings.telegram_api_hash)

    async def save_message(self, message: Any, source: SourceConfig) -> bool:
        saved_media: str | None = None
        if self.settings.download_media and getattr(message, "photo", None):
            try:
                directory = Path("data") / "media" / source.username.lower()
                directory.mkdir(parents=True, exist_ok=True)
                downloaded = await message.download_media(file=str(directory / f"{message.id}"))
                saved_media = str(downloaded) if downloaded else None
            except Exception:
                logger.exception("Source image download failed: {}/{}", source.username, message.id)
        async with self.session_factory() as session:
            saved = await add_source_message(session, channel=source.username, telegram_message_id=message.id,
                telegram_url=message_url(source.username, message.id), published_at=message.date,
                text=message.raw_text or "", views=message.views or 0, forwards=message.forwards or 0,
                source_priority=source.priority, media_type=media_type(message),
                media_path=saved_media,
                reply_to=getattr(getattr(message, "reply_to", None), "reply_to_msg_id", None))
        if saved:
            logger.info("New Telegram message: {}/{}", source.username, message.id)
            return True
        return False

    async def sync(self, limit: int) -> int:
        client = self._client()
        await client.start(phone=self.settings.telegram_phone)
        count = 0
        for source in await self.active_sources():
            async for message in client.iter_messages(source.username, limit=limit):
                await self.save_message(message, source)
                count += 1
        await client.disconnect()
        return count

    async def sync_since(self, hours: int, progress: ProgressHandler | None = None) -> int:
        """Read recent history from every active source without re-authorizing."""
        client = self.client or self._client()
        own_client = self.client is None
        if own_client:
            await client.start(phone=self.settings.telegram_phone)
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        count, stored = 0, 0
        sources = await self.active_sources()
        for source_index, source in enumerate(sources, start=1):
            if progress:
                await progress({"stage": "reading", "channel": source.username, "channels_done": source_index - 1, "channels_total": len(sources), "checked": count, "stored": stored})
            async for message in client.iter_messages(source.username, limit=1000):
                published = message.date if message.date.tzinfo else message.date.replace(tzinfo=timezone.utc)
                if published < since: break
                if await self.save_message(message, source):
                    stored += 1
                count += 1
            if progress:
                await progress({"stage": "reading", "channel": source.username, "channels_done": source_index, "channels_total": len(sources), "checked": count, "stored": stored})
        if own_client:
            await client.disconnect()
        logger.info("Historical sync finished: last {} hours, {} messages checked, {} new", hours, count, stored)
        return stored

    async def run(self) -> None:
        self.client = self._client()
        @self.client.on(events.NewMessage())
        async def receive(event: Any) -> None:
            chat = await event.get_chat()
            username = (getattr(chat, "username", "") or "").lower()
            source = next((item for item in await self.active_sources() if item.username.lower() == username), None)
            if source: await self.save_message(event.message, source)
        await self.client.start(phone=self.settings.telegram_phone)
        logger.info("Listening to {} Telegram channels", len(self.sources))
        await self.client.run_until_disconnected()
