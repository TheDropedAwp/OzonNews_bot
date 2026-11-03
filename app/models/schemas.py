from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

Category = Literal["OZON_NEWS", "OZON_ANALYTICS", "OZON_PROMOTION", "OZON_CASES", "OZON_PRODUCTS"]


class NewsAnalysis(BaseModel):
    relevant: bool
    category: Category | None = None
    importance: int = Field(default=1, ge=1, le=10)
    confidence: float = Field(default=0.0, ge=0, le=1)
    reason: str = ""
    title: str | None = None
    facts: list[str] = []


class GeneratedPost(BaseModel):
    title: str
    text: str


class DuplicateResult(BaseModel):
    is_duplicate: bool
    matched_news_id: int | None = None
    similarity: float = 0.0
    reason: str = ""
