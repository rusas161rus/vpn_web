"""Форматирование для шаблонов: в базе UTC, в интерфейсе — местное время."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo


def to_local(value: datetime | None, timezone: str) -> str:
    """UTC-время из базы → строка «31.12.2026 23:59» в нужном поясе."""

    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(ZoneInfo(timezone)).strftime("%d.%m.%Y %H:%M")
