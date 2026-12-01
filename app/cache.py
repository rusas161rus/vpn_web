"""Простой TTL-кэш в памяти.

Зачем: кабинет читает Remnawave на каждое открытие страницы, а панель
не любит частые запросы. 30–60 секунд кэша хватает, чтобы страница
не «долбила» API.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any


class TTLCache:
    """Кэш «ключ → значение» с временем жизни."""

    def __init__(self, ttl_seconds: float) -> None:
        self._ttl = ttl_seconds
        self._items: dict[str, tuple[float, Any]] = {}

    def clear(self) -> None:
        """Сбросить всё (тесты и ручная инвалидация)."""

        self._items.clear()

    def discard(self, key: str) -> None:
        """Забыть один ключ: данные панели изменились, ждать TTL незачем."""

        self._items.pop(key, None)

    async def get(
        self,
        key: str,
        loader: Callable[[], Awaitable[Any]],
        ttl: float | None = None,
    ) -> Any:
        """Вернуть значение из кэша или загрузить и запомнить.

        `ttl` — необязательный срок для одного ключа: ноды, например,
        нужны свежее остального, потому что кабинет обновляет их в живую.
        Ошибку загрузчика не кэшируем: следующий вызов попробует снова.
        """

        now = time.monotonic()
        cached = self._items.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]

        value = await loader()
        self._items[key] = (now + (self._ttl if ttl is None else ttl), value)
        return value
