from __future__ import annotations

import asyncio
from time import perf_counter
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from app.config import FileConfig, Settings, SourceConfig
from app.llm.base import LLMClient
from app.images.client import ImageClient, PassthroughImageClient
from datetime import datetime

from app.models.db import LLMUsage, NewsItem, PreparedPost, SourceMessage
from app.models.schemas import NewsAnalysis
from app.repositories.admin import record_error
from app.repositories.settings import get_bool_setting, get_text_setting
from app.processing.duplicates import DuplicateDetector
from app.processing.prefilter import passes_prefilter
from app.processing.scoring import calculate_score, freshness_score
from app.repositories.news import create_news, recent_news
from app.repositories.posts import create_post
from app.repositories.source_messages import unprocessed_messages
from app.utils.hashing import text_hash
from app.utils.text import has_unsupported_numbers
from app.utils.scheduling import next_available_slot
from app.llm.prompts import ANALYZE_NEWS_PROMPT, GENERATE_POST_PROMPT


class NewsPipeline:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], settings: Settings, config: FileConfig, llm: LLMClient, image_client: ImageClient | None = None) -> None:
        self.session_factory, self.settings, self.config, self.llm = session_factory, settings, config, llm
        self.image_client = image_client or PassthroughImageClient()
        self.sources = {source.username.lower(): source for source in config.telegram_sources}
        self.duplicates, self.semaphore = DuplicateDetector(), asyncio.Semaphore(settings.max_concurrent_llm_requests)
        self.processing_lock = asyncio.Lock()

    async def _next_slot(self, session, category: str) -> datetime:
        return await next_available_slot(session, category, self.config, self.settings.timezone)

    async def process_pending(self, limit: int = 100, progress=None) -> dict[str, int]:
        """Process one batch at a time, regardless of which UI action started it."""
        async with self.processing_lock:
            return await self._process_pending(limit, progress)

    async def _process_pending(self, limit: int = 100, progress=None) -> dict[str, int]:
        async with self.session_factory() as session:
            messages = await unprocessed_messages(session, limit)
        summary = {"total": len(messages), "processed": 0, "queued": 0, "rejected": 0, "failed": 0}
        for index, message in enumerate(messages, start=1):
            if progress:
                await progress({"stage": "processing", "current": index, "total": len(messages), **summary, "channel": message.channel})
            try:
                result = await self.process_one(message.id)
                if result == "queued": summary["queued"] += 1
                elif result == "rejected": summary["rejected"] += 1
                summary["processed"] += 1
            except Exception as error:
                logger.exception("Processing failed: message_id={}", message.id)
                async with self.session_factory() as session:
                    await record_error(session, "pipeline", error, {"source_message_id": message.id})
                    failed_message = await session.get(SourceMessage, message.id)
                    if failed_message:
                        failed_message.processed = True
                        await session.commit()
                summary["failed"] += 1
        if progress:
            await progress({"stage": "processing", "current": len(messages), "total": len(messages), **summary})
        summary["recovered"] = await self.recover_missing_drafts()
        return summary

    async def recover_missing_drafts(self, limit: int = 20) -> int:
        """Finish news where analysis succeeded but post generation was interrupted."""
        from sqlalchemy import select
        async with self.session_factory() as session:
            candidates = list(await session.scalars(
                select(NewsItem).outerjoin(PreparedPost, PreparedPost.news_item_id == NewsItem.id)
                .where(NewsItem.status == "approved", PreparedPost.id.is_(None)).limit(limit)
            ))
        recovered = 0
        for news in candidates:
            try:
                async with self.session_factory() as session:
                    item = await session.get(NewsItem, news.id)
                    if not item: continue
                    source = await session.get(SourceMessage, item.source_message_id)
                    if not source: continue
                    analysis = NewsAnalysis(relevant=True, category=item.category, importance=item.importance, confidence=item.confidence, reason=item.summary or "", title=item.title, facts=item.facts_json)
                    async with self.semaphore:
                        generation_prompt = await get_text_setting(session, "prompt:generate", GENERATE_POST_PROMPT)
                        generated = await self.llm.generate_post(analysis, source.telegram_url, generation_prompt)
                    image_path, image_mode = await self.image_client.prepare(analysis, generated.text, source.media_path)
                    post = await create_post(session, news_item_id=item.id, destination=item.category or "OZON_NEWS", title=generated.title, text=generated.text, source_url=source.telegram_url, image_path=image_path, image_mode=image_mode, status="review")
                    if await get_bool_setting(session, "auto_approve", self.settings.auto_approve):
                        post.status, post.scheduled_at, item.status = "queued", await self._next_slot(session, post.destination), "queued"
                    await session.commit()
                    recovered += 1
                    logger.info("Recovered missing draft: news_id={}", item.id)
            except Exception as error:
                logger.exception("Draft recovery failed: news_id={}", news.id)
                async with self.session_factory() as session:
                    await record_error(session, "pipeline_recovery", error, {"news_id": news.id})
        return recovered

    async def process_one(self, message_id: int) -> str:
        async with self.session_factory() as session:
            message = await session.get(SourceMessage, message_id)
            if not message or message.processed: return "skipped"
            existing = await session.scalar(
                select(NewsItem).where(NewsItem.source_message_id == message.id)
            )
            if existing:
                prepared = await session.scalar(
                    select(PreparedPost).where(PreparedPost.news_item_id == existing.id)
                )
                message.processed = True
                await session.commit()
                if prepared and prepared.status == "queued":
                    return "queued"
                return "rejected" if existing.status == "rejected" else "review"
            source = self.sources.get(message.channel.lower(), SourceConfig(username=message.channel, priority=message.source_priority, type="media"))
            passed, reason = passes_prefilter(message.text, source, self.config.prefilter)
            if not passed:
                message.processed = True; await session.commit(); logger.info("Prefilter rejected {}: {}", message.id, reason); return "rejected"
            duplicates = await self.duplicates.is_duplicate(message, await recent_news(session))
            if duplicates.is_duplicate:
                message.processed = True; await session.commit(); logger.info("Duplicate found: news_id={}", duplicates.matched_news_id); return "rejected"
            started = perf_counter()
            try:
                async with self.semaphore:
                    analysis_prompt = await get_text_setting(session, "prompt:analyze", ANALYZE_NEWS_PROMPT)
                    analysis = await self.llm.analyze_news(message.text, message.channel, message.telegram_url, message.source_priority, analysis_prompt)
                session.add(LLMUsage(operation="analyze", model=self.settings.llm_model, duration_ms=int((perf_counter() - started) * 1000), success=True))
            except Exception as error:
                session.add(LLMUsage(operation="analyze", model=self.settings.llm_model, duration_ms=int((perf_counter() - started) * 1000), success=False))
                await session.commit()
                raise error
            if not analysis.relevant or not analysis.category or analysis.confidence < self.config.prefilter.min_relevance_confidence:
                reason = analysis.reason or "not_relevant_for_ozon_sellers"
                if analysis.relevant and analysis.confidence < self.config.prefilter.min_relevance_confidence:
                    reason = f"low_seller_relevance_confidence:{analysis.confidence:.2f}"
                await create_news(session, source_message_id=message.id, category=None, title=None, summary=reason, importance=analysis.importance, confidence=analysis.confidence, facts_json=analysis.facts, canonical_hash=None, status="rejected")
                message.processed = True; await session.commit(); return "rejected"
            score = calculate_score(analysis.importance, message.source_priority, freshness_score(message.published_at))
            news = await create_news(session, source_message_id=message.id, category=analysis.category, title=analysis.title, summary=analysis.reason, importance=analysis.importance, confidence=analysis.confidence, facts_json=analysis.facts, canonical_hash=text_hash(" ".join(analysis.facts)), score=score, status="approved")
            started = perf_counter()
            try:
                generation_prompt = await get_text_setting(session, "prompt:generate", GENERATE_POST_PROMPT)
                post = await self.llm.generate_post(analysis, message.telegram_url, generation_prompt)
                session.add(LLMUsage(operation="generate", model=self.settings.llm_model, duration_ms=int((perf_counter() - started) * 1000), success=True))
            except Exception as error:
                session.add(LLMUsage(operation="generate", model=self.settings.llm_model, duration_ms=int((perf_counter() - started) * 1000), success=False))
                await session.commit()
                raise error
            # A Telegram message ID in the mandatory source URL is metadata, not a fact
            # the model has invented, so exclude that URL from the numeric comparison.
            # Operator approval is required before a generated draft enters the
            # publication queue. Numeric mismatches are highlighted separately.
            status = "needs_review" if has_unsupported_numbers(analysis.facts, post.text.replace(message.telegram_url, "")) else "review"
            image_path, image_mode = await self.image_client.prepare(analysis, post.text, message.media_path)
            prepared = await create_post(session, news_item_id=news.id, destination=analysis.category, title=post.title, text=post.text, source_url=message.telegram_url, image_path=image_path, image_mode=image_mode, status=status)
            auto_approve = await get_bool_setting(session, "auto_approve", self.settings.auto_approve)
            if auto_approve and status == "review":
                prepared.status, prepared.scheduled_at, news.status = "queued", await self._next_slot(session, analysis.category), "queued"
                logger.info("Auto-approved: news_id={} scheduled={}", news.id, prepared.scheduled_at)
            else:
                news.status = "needs_review" if status == "needs_review" else "approved"
            message.processed = True
            await session.commit(); logger.info("Added to queue: news_id={}", news.id)
            return "queued" if prepared.status == "queued" else "review"
