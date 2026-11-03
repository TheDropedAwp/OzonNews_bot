from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import FileConfig, Settings
from app.models.db import AppSetting, DestinationChannel, ManagedSource, NewsItem, PreparedPost, PublicationSlot, SourceMessage, SystemError
from app.repositories.admin import audit
from app.repositories.settings import delete_setting, get_bool_setting, get_int_setting, get_text_setting, set_bool_setting, set_int_setting, set_text_setting
from app.llm.prompts import ANALYZE_NEWS_PROMPT, GENERATE_POST_PROMPT
from app.utils.scheduling import next_available_slot
from app.telegram.publisher import TelegramPublisher


class AdminService:
    MODEL_CHOICES = {
        "gpt-6-luna": "GPT-6 Luna · экономично",
        "gpt-6-sol": "GPT-6 Sol · баланс",
        "gpt-6-astra": "GPT-6 Astra · максимум качества",
        "gpt-5.6-luna": "GPT-5.6 Luna · бюджетно",
    }
    def __init__(self, sessions: async_sessionmaker[AsyncSession], settings: Settings, config: FileConfig) -> None:
        self.sessions, self.settings, self.config = sessions, settings, config

    async def ensure_defaults(self) -> None:
        """Import config defaults once; never overwrite operator edits in SQLite."""
        async with self.sessions() as session:
            for source in self.config.telegram_sources:
                if not await session.get(ManagedSource, source.username.lower()):
                    session.add(ManagedSource(username=source.username.lower(), source_type=source.type, priority=source.priority, enabled=True))
            for category in self.config.destinations:
                for time in self.config.publication_times:
                    exists = await session.scalar(select(PublicationSlot).where(PublicationSlot.category == category, PublicationSlot.time == time))
                    if not exists: session.add(PublicationSlot(category=category, time=time))
            await session.commit()

    async def dashboard(self) -> dict[str, object]:
        async with self.sessions() as session:
            incoming = await session.scalar(select(func.count()).select_from(NewsItem).where(NewsItem.status.in_(["approved", "needs_review"]))) or 0
            review = await session.scalar(select(func.count()).select_from(PreparedPost).where(PreparedPost.status.in_(["review", "needs_review"]))) or 0
            queued = await session.scalar(select(func.count()).select_from(PreparedPost).where(PreparedPost.status == "queued")) or 0
            today = datetime.now(ZoneInfo(self.settings.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
            published = await session.scalar(select(func.count()).select_from(PreparedPost).where(PreparedPost.status == "published", PreparedPost.published_at >= today)) or 0
            errors = await session.scalar(select(func.count()).select_from(SystemError).where(SystemError.resolved.is_(False))) or 0
            last = (await session.scalars(select(SourceMessage).order_by(SourceMessage.published_at.desc()).limit(1))).first()
            next_post = (await session.scalars(select(PreparedPost).where(PreparedPost.status == "queued").order_by(PreparedPost.scheduled_at, PreparedPost.created_at).limit(1))).first()
        return {"incoming": incoming, "review": review, "queued": queued, "published": published, "errors": errors, "last": last, "next": next_post}

    async def list_news(self, status: str = "approved") -> list[NewsItem]:
        async with self.sessions() as session:
            condition = NewsItem.status.in_(["approved", "needs_review"]) if status == "incoming" else NewsItem.status == status
            return list(await session.scalars(select(NewsItem).where(condition).order_by(NewsItem.importance.desc(), NewsItem.created_at.desc())))

    async def list_posts(self, status: str = "queued") -> list[PreparedPost]:
        async with self.sessions() as session:
            return list(await session.scalars(select(PreparedPost).where(PreparedPost.status == status).order_by(PreparedPost.scheduled_at, PreparedPost.created_at)))

    async def news_card(self, news_id: int) -> tuple[NewsItem | None, SourceMessage | None, PreparedPost | None]:
        async with self.sessions() as session:
            news = await session.get(NewsItem, news_id)
            if not news: return None, None, None
            source = await session.get(SourceMessage, news.source_message_id)
            post = (await session.scalars(select(PreparedPost).where(PreparedPost.news_item_id == news.id))).first()
            return news, source, post

    async def post_card(self, post_id: int) -> tuple[PreparedPost | None, NewsItem | None, SourceMessage | None]:
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post: return None, None, None
            news = await session.get(NewsItem, post.news_item_id)
            source = await session.get(SourceMessage, news.source_message_id) if news else None
            return post, news, source

    async def next_slot(self, category: str, after: datetime | None = None) -> datetime:
        async with self.sessions() as session:
            return await next_available_slot(session, category, self.config, self.settings.timezone, after)

    async def prompt(self, kind: str) -> tuple[str, bool]:
        defaults = {"analyze": ANALYZE_NEWS_PROMPT, "generate": GENERATE_POST_PROMPT}
        if kind not in defaults:
            raise ValueError("Unknown prompt kind")
        async with self.sessions() as session:
            item = await session.get(AppSetting, f"prompt:{kind}")
            return await get_text_setting(session, f"prompt:{kind}", defaults[kind]), bool(item and item.value.strip())

    async def set_prompt(self, admin_id: int, kind: str, value: str) -> bool:
        # Telegram limits a normal bot message to 4,096 characters; leave room
        # for the user to send the prompt in one message from the control panel.
        if kind not in {"analyze", "generate"} or not 100 <= len(value.strip()) <= 3_500:
            return False
        async with self.sessions() as session:
            await set_text_setting(session, f"prompt:{kind}", value)
            await audit(session, admin_id, "prompt_change", "setting", f"prompt:{kind}")
        return True

    async def reset_prompt(self, admin_id: int, kind: str) -> bool:
        if kind not in {"analyze", "generate"}:
            return False
        async with self.sessions() as session:
            await delete_setting(session, f"prompt:{kind}")
            await audit(session, admin_id, "prompt_reset", "setting", f"prompt:{kind}")
        return True

    async def approve(self, admin_id: int, news_id: int) -> PreparedPost | None:
        async with self.sessions() as session:
            news = await session.get(NewsItem, news_id)
            if not news or news.status not in {"approved", "new", "needs_review"}: return None
            post = (await session.scalars(select(PreparedPost).where(PreparedPost.news_item_id == news.id))).first()
            if not post: return None
            post.status, post.scheduled_at = "queued", await self.next_slot(post.destination)
            news.status, news.approved_by, news.reviewed_at = "queued", admin_id, datetime.now(ZoneInfo(self.settings.timezone))
            await session.commit(); await audit(session, admin_id, "post_approve", "news", news_id, {"post_id": post.id})
            return post

    async def reject(self, admin_id: int, news_id: int, reason: str) -> bool:
        async with self.sessions() as session:
            news = await session.get(NewsItem, news_id)
            if not news or news.status in {"published", "rejected"}: return False
            news.status, news.rejection_reason, news.reviewed_at = "rejected", reason[:512], datetime.now(ZoneInfo(self.settings.timezone))
            post = (await session.scalars(select(PreparedPost).where(PreparedPost.news_item_id == news.id))).first()
            if post and post.status != "published": post.status = "deleted"
            await session.commit(); await audit(session, admin_id, "post_reject", "news", news_id, {"reason": reason})
            return True

    async def stage_edit(self, admin_id: int, post_id: int, text: str) -> bool:
        post, _, _ = await self.post_card(post_id)
        return bool(post and post.status in {"queued", "needs_review"} and not post.published_at and len(text.strip()) >= 20)

    async def save_edit(self, admin_id: int, post_id: int, text: str, title: str | None = None) -> bool:
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post or post.status not in {"queued", "needs_review"} or post.published_at: return False
            post.text, post.body = text.strip(), text.strip()
            if title is not None: post.title = title.strip()[:512]
            await session.commit(); await audit(session, admin_id, "post_edit", "post", post_id)
            return True

    async def reschedule(self, admin_id: int, post_id: int, scheduled_at: datetime) -> bool:
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post or post.status != "queued" or post.published_at: return False
            post.scheduled_at = scheduled_at; await session.commit(); await audit(session, admin_id, "post_reschedule", "post", post_id, {"scheduled_at": scheduled_at.isoformat()})
            return True

    async def change_category(self, admin_id: int, post_id: int, category: str) -> bool:
        if category not in self.config.destinations: return False
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post or post.status != "queued" or post.published_at: return False
            news = await session.get(NewsItem, post.news_item_id)
            post.destination, post.scheduled_at = category, await self.next_slot(category)
            if news: news.category = category
            await session.commit(); await audit(session, admin_id, "category_change", "post", post_id, {"category": category})
            return True

    async def delete_post(self, admin_id: int, post_id: int) -> bool:
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post or post.status not in {"queued", "needs_review"} or post.published_at: return False
            post.status = "deleted"
            news = await session.get(NewsItem, post.news_item_id)
            if news: news.status = "rejected"
            await session.commit(); await audit(session, admin_id, "post_delete", "post", post_id)
            return True

    async def publish_now(self, admin_id: int, post_id: int) -> tuple[str, PreparedPost | None]:
        """Publish once; dry-run deliberately leaves the DB state untouched."""
        async with self.sessions() as session:
            post = await session.get(PreparedPost, post_id)
            if not post or post.status != "queued" or post.published_at: return "unavailable", None
            destination = await session.scalar(select(DestinationChannel).where(DestinationChannel.category == post.destination, DestinationChannel.enabled.is_(True)))
            fallback = self.config.destinations.get(post.destination)
            channel_id = str(destination.chat_id) if destination else (fallback.channel_id if fallback else "")
            if not channel_id: return "destination_missing", post
            if await get_bool_setting(session, "dry_run", self.settings.dry_run): return "dry_run", post
            if not self.settings.telegram_bot_token: return "token_missing", post
            post.status = "publishing"; await session.commit()
        try:
            message_id = await TelegramPublisher(self.settings.telegram_bot_token).publish(channel_id, post.text, post.image_path)
        except Exception:
            async with self.sessions() as session:
                failed = await session.get(PreparedPost, post_id)
                if failed and failed.status == "publishing": failed.status = "queued"; await session.commit()
            raise
        async with self.sessions() as session:
            published = await session.get(PreparedPost, post_id)
            if not published: return "unavailable", None
            published.status, published.published_at, published.telegram_message_id = "published", datetime.now(ZoneInfo(self.settings.timezone)), message_id
            news = await session.get(NewsItem, published.news_item_id)
            if news: news.status = "published"
            await session.commit(); await audit(session, admin_id, "publish_now", "post", post_id, {"telegram_message_id": message_id})
            return "published", published

    async def daily_limit(self, category: str) -> int:
        async with self.sessions() as session:
            default = self.config.daily_limits.get(category, self.config.daily_limits.get("default", 3))
            return await get_int_setting(session, f"daily_limit:{category}", default)

    async def runtime_dry_run(self) -> bool:
        async with self.sessions() as session:
            return await get_bool_setting(session, "dry_run", self.settings.dry_run)

    async def auto_approval(self) -> bool:
        async with self.sessions() as session:
            return await get_bool_setting(session, "auto_approve", self.settings.auto_approve)

    async def active_model(self) -> str:
        async with self.sessions() as session:
            item = await session.get(AppSetting, "llm_model")
            return item.value if item and item.value else self.settings.llm_model

    async def set_active_model(self, admin_id: int, model: str) -> bool:
        if model not in self.MODEL_CHOICES:
            return False
        async with self.sessions() as session:
            item = await session.get(AppSetting, "llm_model")
            if item: item.value = model
            else: session.add(AppSetting(key="llm_model", value=model))
            await session.commit()
            await audit(session, admin_id, "model_change", "setting", "llm_model", {"model": model})
        return True

    async def set_auto_approval(self, admin_id: int, value: bool) -> bool:
        async with self.sessions() as session:
            await set_bool_setting(session, "auto_approve", value)
            await audit(session, admin_id, "auto_approval_change", "setting", "auto_approve", {"value": value})
        return value

    async def set_runtime_dry_run(self, admin_id: int, value: bool) -> bool:
        async with self.sessions() as session:
            await set_bool_setting(session, "dry_run", value)
            await audit(session, admin_id, "dry_run_change", "setting", "dry_run", {"value": value})
        return value

    async def list_sources(self) -> list[ManagedSource]:
        async with self.sessions() as session:
            return list(await session.scalars(select(ManagedSource).order_by(ManagedSource.enabled.desc(), ManagedSource.priority.desc(), ManagedSource.username)))

    async def register_destination(self, chat_id: int, title: str, username: str | None) -> DestinationChannel:
        """Remember a channel as soon as Telegram reports the bot was added."""
        async with self.sessions() as session:
            channel = await session.get(DestinationChannel, chat_id)
            if channel:
                channel.title, channel.username = title[:255], username
            else:
                channel = DestinationChannel(chat_id=chat_id, title=title[:255], username=username, enabled=False)
                session.add(channel)
            await session.commit()
            return channel

    async def list_destinations(self) -> list[DestinationChannel]:
        async with self.sessions() as session:
            return list(await session.scalars(select(DestinationChannel).order_by(DestinationChannel.enabled.desc(), DestinationChannel.title)))

    async def destination(self, chat_id: int) -> DestinationChannel | None:
        async with self.sessions() as session:
            return await session.get(DestinationChannel, chat_id)

    async def set_destination_category(self, admin_id: int, chat_id: int, category: str) -> DestinationChannel | None:
        if category not in self.config.destinations: return None
        async with self.sessions() as session:
            channel = await session.get(DestinationChannel, chat_id)
            if not channel: return None
            previous = await session.scalar(select(DestinationChannel).where(DestinationChannel.category == category, DestinationChannel.enabled.is_(True)))
            if previous and previous.chat_id != chat_id:
                previous.enabled = False
            channel.category, channel.enabled = category, True
            await session.commit(); await audit(session, admin_id, "destination_category", "destination", chat_id, {"category": category})
            return channel

    async def set_destination_enabled(self, admin_id: int, chat_id: int, enabled: bool) -> bool:
        async with self.sessions() as session:
            channel = await session.get(DestinationChannel, chat_id)
            if not channel: return False
            channel.enabled = enabled; await session.commit(); await audit(session, admin_id, "destination_enabled", "destination", chat_id, {"enabled": enabled})
            return True

    async def remove_destination(self, admin_id: int, chat_id: int) -> bool:
        async with self.sessions() as session:
            channel = await session.get(DestinationChannel, chat_id)
            if not channel: return False
            channel.enabled, channel.category = False, None
            await session.commit(); await audit(session, admin_id, "destination_remove", "destination", chat_id)
            return True

    async def destination_for(self, category: str) -> DestinationChannel | None:
        async with self.sessions() as session:
            return await session.scalar(select(DestinationChannel).where(DestinationChannel.category == category, DestinationChannel.enabled.is_(True)))

    async def toggle_source(self, admin_id: int, username: str) -> ManagedSource | None:
        async with self.sessions() as session:
            source = await session.get(ManagedSource, username)
            if not source: return None
            source.enabled = not source.enabled; await session.commit(); await audit(session, admin_id, "source_toggle", "source", username, {"enabled": source.enabled})
            return source

    async def change_source_priority(self, admin_id: int, username: str, delta: int) -> ManagedSource | None:
        async with self.sessions() as session:
            source = await session.get(ManagedSource, username)
            if not source: return None
            source.priority = min(10, max(1, source.priority + delta)); await session.commit(); await audit(session, admin_id, "source_priority", "source", username, {"priority": source.priority})
            return source

    async def add_source(self, admin_id: int, username: str, source_type: str = "media", priority: int = 6) -> ManagedSource | None:
        username = username.lower().lstrip("@").replace("https://t.me/", "").strip("/")
        if not username or "/" in username: return None
        async with self.sessions() as session:
            if await session.get(ManagedSource, username): return None
            source = ManagedSource(username=username, source_type=source_type, priority=min(10, max(1, priority)), enabled=True)
            session.add(source); await session.commit(); await audit(session, admin_id, "source_add", "source", username)
            return source

    async def slots(self, category: str) -> list[PublicationSlot]:
        async with self.sessions() as session:
            return list(await session.scalars(select(PublicationSlot).where(PublicationSlot.category == category).order_by(PublicationSlot.time)))

    async def add_slot(self, admin_id: int, category: str, value: str) -> bool:
        try: datetime.strptime(value, "%H:%M")
        except ValueError: return False
        async with self.sessions() as session:
            exists = await session.scalar(select(PublicationSlot).where(PublicationSlot.category == category, PublicationSlot.time == value))
            if exists: return False
            session.add(PublicationSlot(category=category, time=value)); await session.commit(); await audit(session, admin_id, "schedule_add", "category", category, {"time": value})
            return True

    async def delete_slot(self, admin_id: int, slot_id: int) -> bool:
        async with self.sessions() as session:
            slot = await session.get(PublicationSlot, slot_id)
            if not slot: return False
            category, value = slot.category, slot.time
            await session.delete(slot); await session.commit(); await audit(session, admin_id, "schedule_delete", "category", category, {"time": value})
            return True

    async def update_daily_limit(self, admin_id: int, category: str, delta: int) -> int:
        async with self.sessions() as session:
            current = await self.daily_limit(category)
            result = await set_int_setting(session, f"daily_limit:{category}", current + delta)
            await audit(session, admin_id, "limit_change", "category", category, {"value": result})
            return result

    async def statistics(self, days: int = 1) -> dict[str, int]:
        start = datetime.now(ZoneInfo(self.settings.timezone)) - timedelta(days=days)
        async with self.sessions() as session:
            received = await session.scalar(select(func.count()).select_from(SourceMessage).where(SourceMessage.published_at >= start)) or 0
            processed = await session.scalar(select(func.count()).select_from(SourceMessage).where(SourceMessage.published_at >= start, SourceMessage.processed.is_(True))) or 0
            relevant = await session.scalar(select(func.count()).select_from(NewsItem).where(NewsItem.created_at >= start, NewsItem.status.in_(["approved", "queued", "published", "needs_review"]))) or 0
            rejected = await session.scalar(select(func.count()).select_from(NewsItem).where(NewsItem.created_at >= start, NewsItem.status == "rejected")) or 0
            queued = await session.scalar(select(func.count()).select_from(PreparedPost).where(PreparedPost.created_at >= start, PreparedPost.status == "queued")) or 0
            published = await session.scalar(select(func.count()).select_from(PreparedPost).where(PreparedPost.published_at >= start, PreparedPost.status == "published")) or 0
            errors = await session.scalar(select(func.count()).select_from(SystemError).where(SystemError.created_at >= start)) or 0
        return {"received": received, "processed": processed, "relevant": relevant, "rejected": rejected, "queued": queued, "published": published, "errors": errors}

    async def recent_errors(self, limit: int = 10) -> list[SystemError]:
        async with self.sessions() as session:
            return list(await session.scalars(select(SystemError).where(SystemError.resolved.is_(False)).order_by(SystemError.created_at.desc()).limit(limit)))
