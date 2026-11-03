from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import FileConfig
from app.models.db import PreparedPost, PublicationSlot


def _local_slot_key(value: datetime, timezone_name: str) -> str:
    zone = ZoneInfo(timezone_name)
    local = value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)
    return local.strftime("%Y-%m-%d %H:%M")


async def next_available_slot(session: AsyncSession, category: str, config: FileConfig, timezone_name: str, after: datetime | None = None) -> datetime:
    """Return the first future slot not already reserved by this destination."""
    zone = ZoneInfo(timezone_name)
    now = after or datetime.now(zone)
    times = list(await session.scalars(
        select(PublicationSlot.time)
        .where(PublicationSlot.category == category, PublicationSlot.enabled.is_(True))
        .order_by(PublicationSlot.time)
    ))
    times = sorted(times or config.publication_times)
    if not times:
        return now + timedelta(days=1)

    reserved = list(await session.scalars(
        select(PreparedPost.scheduled_at).where(
            PreparedPost.destination == category,
            PreparedPost.status.in_(("queued", "publishing")),
            PreparedPost.published_at.is_(None),
            PreparedPost.scheduled_at.is_not(None),
        )
    ))
    occupied = {_local_slot_key(value, timezone_name) for value in reserved if value}
    for offset in range(31):
        day = (now + timedelta(days=offset)).date()
        for time in times:
            candidate = datetime.strptime(f"{day.isoformat()} {time}", "%Y-%m-%d %H:%M").replace(tzinfo=zone)
            if candidate > now and _local_slot_key(candidate, timezone_name) not in occupied:
                return candidate
    # A full month of slots is reserved. Keep a predictable future fallback.
    return now + timedelta(days=31)
