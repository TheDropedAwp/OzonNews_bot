from __future__ import annotations

from app.config import PrefilterConfig, SourceConfig


def passes_prefilter(text: str, source: SourceConfig, config: PrefilterConfig) -> tuple[bool, str]:
    normalized = text.lower().strip()
    if source.type != "official" and len(normalized) < config.min_text_length:
        return False, "short_non_official_message"
    if any(keyword.lower() in normalized for keyword in config.ad_keywords):
        return False, "advertising_keyword"
    if any(keyword.lower() in normalized for keyword in config.irrelevant_keywords):
        return False, "irrelevant_keyword"
    if not normalized:
        return False, "empty_message"
    return True, "passed"
