from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db import PreparedPost


async def create_post(session: AsyncSession, **values: object) -> PreparedPost:
    post = PreparedPost(**values)  # type: ignore[arg-type]
    session.add(post)
    await session.flush()
    return post


async def queued_posts(session: AsyncSession) -> list[PreparedPost]:
    result = await session.scalars(select(PreparedPost).where(PreparedPost.status == "queued").order_by(PreparedPost.created_at))
    return list(result)
