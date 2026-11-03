from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db import SourceMessage
from app.utils.hashing import text_hash


async def add_source_message(session: AsyncSession, **values: object) -> SourceMessage | None:
    values["text_hash"] = text_hash(str(values.get("text", "")))
    message = SourceMessage(**values)  # type: ignore[arg-type]
    session.add(message)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return None
    await session.refresh(message)
    return message


async def unprocessed_messages(session: AsyncSession, limit: int = 100) -> list[SourceMessage]:
    result = await session.scalars(select(SourceMessage).where(SourceMessage.processed.is_(False)).order_by(SourceMessage.published_at).limit(limit))
    return list(result)
