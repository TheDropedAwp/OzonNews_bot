from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from app.config import FileConfig, Settings
from app.models.db import DestinationChannel, NewsItem, PreparedPost, PublicationSlot
from app.repositories.settings import get_bool_setting, get_int_setting
from app.repositories.admin import record_error
from app.telegram.publisher import TelegramPublisher


class PublicationScheduler:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], settings: Settings, config: FileConfig) -> None:
        self.session_factory, self.settings, self.config = session_factory, settings, config
        self.scheduler = AsyncIOScheduler(timezone=ZoneInfo(settings.timezone))

    def start(self) -> None:
        # Slots are persisted in SQLite and can be changed from the panel.
        # A lightweight minute tick means new slots take effect without restart.
        self.scheduler.add_job(self.publish_due, "cron", second=0, id="publication-dispatch", replace_existing=True)
        self.scheduler.start()

    async def publish_due(self) -> None:
        now = datetime.now(ZoneInfo(self.settings.timezone))
        async with self.session_factory() as session:
            categories = list(await session.scalars(select(PublicationSlot.category).where(PublicationSlot.enabled.is_(True), PublicationSlot.time == now.strftime("%H:%M"))))
        if categories:
            await self.publish_best(set(categories))

    async def publish_best(self, categories: set[str] | None = None) -> None:
        async with self.session_factory() as session:
            destinations = self.config.destinations
            for category, destination in destinations.items():
                if categories is not None and category not in categories:
                    continue
                dynamic_destination = await session.scalar(select(DestinationChannel).where(DestinationChannel.category == category, DestinationChannel.enabled.is_(True)))
                channel_id = str(dynamic_destination.chat_id) if dynamic_destination else destination.channel_id
                if not channel_id:
                    continue
                configured_limit = self.config.daily_limits.get(category, self.config.daily_limits.get("default", 3))
                daily_limit = await get_int_setting(session, f"daily_limit:{category}", configured_limit)
                today_start = datetime.now(ZoneInfo(self.settings.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
                published_today = await session.scalar(select(func.count()).select_from(PreparedPost).where(
                    PreparedPost.destination == category,
                    PreparedPost.status == "published",
                    PreparedPost.published_at >= today_start,
                )) or 0
                if published_today >= daily_limit:
                    logger.info("Daily limit reached: destination={} limit={}", category, daily_limit)
                    continue
                now = datetime.now(ZoneInfo(self.settings.timezone))
                query = (select(PreparedPost).join(NewsItem).where(PreparedPost.destination == category, PreparedPost.status == "queued", PreparedPost.published_at.is_(None), NewsItem.status == "queued", or_(PreparedPost.scheduled_at.is_(None), PreparedPost.scheduled_at <= now)).order_by(NewsItem.score.desc(), NewsItem.created_at.desc()).limit(1).with_for_update())
                post = (await session.scalars(query)).first()
                if not post: continue
                if await get_bool_setting(session, "dry_run", self.settings.dry_run):
                    logger.info("[DRY RUN] Destination: {}\nGenerated post:\n{}", category, post.text)
                    continue
                if not self.settings.telegram_bot_token:
                    logger.error("TELEGRAM_BOT_TOKEN is missing; cannot publish")
                    continue
                post.status = "publishing"; await session.commit()
                try:
                    post.telegram_message_id = await TelegramPublisher(self.settings.telegram_bot_token).publish(channel_id, post.text, post.image_path)
                    post.published_at, post.status = datetime.now(timezone.utc), "published"
                    news = await session.get(NewsItem, post.news_item_id)
                    if news:
                        news.status = "published"
                    await session.commit(); logger.info("Published: destination={} id={}", category, post.telegram_message_id)
                except Exception as error:
                    post.status = "queued"; await session.commit()
                    await record_error(session, "publisher", error, {"post_id": post.id, "destination": category})
                    logger.exception("Telegram publication failed")
