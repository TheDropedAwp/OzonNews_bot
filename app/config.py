from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SourceConfig(BaseModel):
    username: str
    priority: int = Field(ge=1, le=10)
    type: Literal["official", "media", "community"] = "media"


class DestinationConfig(BaseModel):
    channel_id: str = ""


class PrefilterConfig(BaseModel):
    min_text_length: int = 80
    ad_keywords: list[str] = []
    irrelevant_keywords: list[str] = []
    min_relevance_confidence: float = Field(default=0.7, ge=0, le=1)


class FileConfig(BaseModel):
    telegram_sources: list[SourceConfig]
    destinations: dict[str, DestinationConfig]
    publication_times: list[str] = ["12:00", "15:00", "18:00"]
    daily_limits: dict[str, int] = {"default": 3}
    prefilter: PrefilterConfig = PrefilterConfig()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)
    telegram_api_id: int | None = None
    telegram_api_hash: str | None = None
    telegram_phone: str | None = None
    telegram_bot_token: str | None = None
    telegram_admin_ids: str = ""
    llm_provider: str = "mock"
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str | None = None
    database_url: str = "sqlite+aiosqlite:///data/app.db"
    timezone: str = "Europe/Moscow"
    max_concurrent_llm_requests: int = 2
    llm_request_delay_ms: int = 500
    dry_run: bool = False
    auto_approve: bool = False
    download_media: bool = True
    image_provider: str = "openai"
    image_model: str = "gpt-image-2"
    generate_images: bool = True
    telegram_session: str = "data/telegram_user"

    @property
    def admin_ids(self) -> set[int]:
        return {int(value.strip()) for value in self.telegram_admin_ids.split(",") if value.strip()}


def load_config(path: str | Path = "config.yaml") -> FileConfig:
    with Path(path).open(encoding="utf-8") as file:
        return FileConfig.model_validate(yaml.safe_load(file))
