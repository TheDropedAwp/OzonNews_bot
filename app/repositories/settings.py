from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db import AppSetting


async def get_int_setting(session: AsyncSession, key: str, default: int) -> int:
    item = await session.get(AppSetting, key)
    try:
        return max(0, int(item.value)) if item else default
    except ValueError:
        return default


async def set_int_setting(session: AsyncSession, key: str, value: int) -> int:
    value = max(0, value)
    item = await session.get(AppSetting, key)
    if item:
        item.value = str(value)
    else:
        session.add(AppSetting(key=key, value=str(value)))
    await session.commit()
    return value


async def get_bool_setting(session: AsyncSession, key: str, default: bool) -> bool:
    item = await session.get(AppSetting, key)
    if not item: return default
    return item.value.lower() in {"1", "true", "yes", "on"}


async def set_bool_setting(session: AsyncSession, key: str, value: bool) -> bool:
    item = await session.get(AppSetting, key)
    if item: item.value = "true" if value else "false"
    else: session.add(AppSetting(key=key, value="true" if value else "false"))
    await session.commit()
    return value


async def get_text_setting(session: AsyncSession, key: str, default: str) -> str:
    item = await session.get(AppSetting, key)
    return item.value.strip() if item and item.value.strip() else default


async def set_text_setting(session: AsyncSession, key: str, value: str) -> str:
    value = value.strip()
    item = await session.get(AppSetting, key)
    if item:
        item.value = value
    else:
        session.add(AppSetting(key=key, value=value))
    await session.commit()
    return value


async def delete_setting(session: AsyncSession, key: str) -> bool:
    item = await session.get(AppSetting, key)
    if not item:
        return False
    await session.delete(item)
    await session.commit()
    return True
