from __future__ import annotations

from datetime import datetime, timezone


def freshness_score(published_at: datetime) -> float:
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    age_hours = max(0.0, (datetime.now(timezone.utc) - published_at).total_seconds() / 3600)
    return max(0.0, 10.0 - age_hours / 24)


def calculate_score(importance: int, source_priority: int, freshness: float) -> float:
    return importance * 0.6 + source_priority * 0.3 + freshness * 0.1
