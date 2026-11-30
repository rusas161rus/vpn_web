"""Ограничитель частоты запросов в памяти процесса.

Зачем в памяти: у кабинета один процесс uvicorn, а таблица в БД ради
10 запросов в минуту — лишняя запись на каждый вход. Если когда-нибудь
появится несколько процессов, ограничитель переедет в Redis или в БД.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque


class SlidingWindow:
    """Скользящее окно: не больше `limit` событий за `window` секунд."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(
        self,
        key: str,
        limit: int,
        window_seconds: float,
        *,
        now: float | None = None,
    ) -> bool:
        """True — запрос можно выполнить; False — лимит исчерпан."""

        current = time.monotonic() if now is None else now
        hits = self._hits[key]

        # Выбрасываем всё, что старше окна.
        while hits and current - hits[0] > window_seconds:
            hits.popleft()

        if not hits:
            # Пустая очередь не должна занимать память вечно.
            del self._hits[key]
            hits = self._hits[key]

        if len(hits) >= max(limit, 1):
            return False

        hits.append(current)
        return True

    def reset(self) -> None:
        """Очистить состояние (нужно тестам и перезапуску)."""

        self._hits.clear()
