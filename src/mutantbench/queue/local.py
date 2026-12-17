"""In-process work queue for local grading and integration tests."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass
class LocalQueue(Generic[T]):
    _items: deque[T]

    def __init__(self) -> None:
        self._items = deque()

    def push(self, item: T) -> None:
        self._items.append(item)

    def pop(self) -> T | None:
        return self._items.popleft() if self._items else None

    def __len__(self) -> int:
        return len(self._items)
