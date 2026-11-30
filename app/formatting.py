"""Форматирование для шаблонов и API.

В базе время всегда в UTC: показываем в поясе сервиса, отдаём в ISO 8601.
"""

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


def tolocal_date(value: datetime | None, timezone: str) -> str:
    """Дата без времени: «31.12.2026»."""

    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(ZoneInfo(timezone)).strftime("%d.%m.%Y")


def iso_utc(value: datetime | None) -> str | None:
    """UTC → «2026-12-31T20:59:59Z», как в контракте web API."""

    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_local(value: str | None, timezone: str) -> datetime | None:
    """Ввод из формы (`2026-12-31` или `2026-12-31T23:59`) → UTC.

    Пустая строка — это «без срока», а не ошибка.
    """

    text = (value or "").strip()
    if not text:
        return None

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone))
    return parsed.astimezone(UTC)
