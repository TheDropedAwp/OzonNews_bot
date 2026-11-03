from __future__ import annotations

from rapidfuzz.fuzz import ratio

from app.models.db import NewsItem, SourceMessage
from app.models.schemas import DuplicateResult
from app.utils.hashing import normalize_text, text_hash


class DuplicateDetector:
    def __init__(self, threshold: float = 85.0) -> None: self.threshold = threshold

    async def is_duplicate(self, current: SourceMessage, recent_news: list[NewsItem]) -> DuplicateResult:
        current_normalized = normalize_text(current.text)
        current_hash = text_hash(current.text)
        for news in recent_news:
            source = news.source_message
            if not source: continue
            if source.text_hash == current_hash:
                return DuplicateResult(is_duplicate=True, matched_news_id=news.id, similarity=100, reason="exact_hash")
            similarity = ratio(current_normalized, normalize_text(source.text))
            if similarity >= self.threshold:
                return DuplicateResult(is_duplicate=True, matched_news_id=news.id, similarity=similarity, reason="fuzzy_similarity")
        return DuplicateResult(is_duplicate=False)
