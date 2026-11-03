from __future__ import annotations

from abc import ABC, abstractmethod
from app.models.schemas import GeneratedPost, NewsAnalysis


class LLMClient(ABC):
    @abstractmethod
    async def analyze_news(self, news: str, source: str, source_url: str, source_priority: int, system_prompt: str | None = None) -> NewsAnalysis: ...
    @abstractmethod
    async def generate_post(self, news: NewsAnalysis, source_url: str, system_prompt: str | None = None) -> GeneratedPost: ...
