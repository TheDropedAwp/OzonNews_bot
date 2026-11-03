from __future__ import annotations

import re

NUMBER_RE = re.compile(r"\b\d+(?:[,.]\d+)?(?:\s?(?:%|₽|руб\.?|тыс\.?|млн))?\b|\b\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\b", re.I)


def truncate_preserving_words(text: str, limit: int = 6000) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)
    return text[:cut if cut > 0 else limit] + "…"


def extract_numeric_facts(text: str) -> set[str]:
    return {item.lower().replace(" ", "") for item in NUMBER_RE.findall(text)}


def has_unsupported_numbers(facts: list[str], post: str) -> bool:
    source_numbers = extract_numeric_facts(" ".join(facts))
    post_numbers = extract_numeric_facts(post)
    return not post_numbers.issubset(source_numbers)
