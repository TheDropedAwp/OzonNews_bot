from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.db import NewsItem, SourceMessage


async def recent_news(session: AsyncSession, limit: int = 100) -> list[NewsItem]:
    result = await session.scalars(select(NewsItem).options(selectinload(NewsItem.source_message)).order_by(NewsItem.created_at.desc()).limit(limit))
    return list(result)


async def create_news(session: AsyncSession, **values: object) -> NewsItem:
    item = NewsItem(**values)  # type: ignore[arg-type]
    session.add(item)
    await session.flush()
    return item
