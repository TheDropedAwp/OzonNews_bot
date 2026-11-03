from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Generic, Sequence, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class Page(Generic[T]):
    items: Sequence[T]
    current: int
    total: int


class Paginator(Generic[T]):
    def __init__(self, items: Sequence[T], page: int = 1, per_page: int = 8) -> None:
        self.items, self.page, self.per_page = items, max(1, page), per_page

    def get(self) -> Page[T]:
        total = max(1, ceil(len(self.items) / self.per_page))
        current = min(self.page, total)
        start = (current - 1) * self.per_page
        return Page(self.items[start:start + self.per_page], current, total)
