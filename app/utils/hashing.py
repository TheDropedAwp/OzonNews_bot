from __future__ import annotations

import hashlib
import re

URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
EMOJI_RE = re.compile("[\U00010000-\U0010ffff]", flags=re.UNICODE)
PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_text(text: str) -> str:
    value = URL_RE.sub(" ", text.lower())
    value = EMOJI_RE.sub(" ", value)
    value = PUNCT_RE.sub(" ", value)
    return " ".join(value.split())


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()
