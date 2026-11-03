from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db import AdminAction, AdminSession, SystemError


async def get_state(session: AsyncSession, admin_id: int) -> AdminSession | None:
    return await session.get(AdminSession, admin_id)


async def set_state(session: AsyncSession, admin_id: int, state: str | None, payload: dict[str, Any] | None = None) -> None:
    item = await session.get(AdminSession, admin_id)
    if item:
        item.state, item.payload_json = state, payload or {}
    else:
        session.add(AdminSession(admin_id=admin_id, state=state, payload_json=payload or {}))
    await session.commit()


async def audit(session: AsyncSession, admin_id: int, action: str, entity_type: str, entity_id: str | int | None = None, data: dict[str, Any] | None = None) -> None:
    session.add(AdminAction(admin_id=admin_id, action=action, entity_type=entity_type, entity_id=str(entity_id) if entity_id is not None else None, data_json=data or {}))
    await session.commit()


async def record_error(session: AsyncSession, component: str, error: Exception, context: dict[str, Any] | None = None) -> None:
    session.add(SystemError(component=component, error_type=type(error).__name__, message=str(error)[:2000], context_json=context or {}))
    await session.commit()
