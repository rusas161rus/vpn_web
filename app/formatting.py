"""Форматирование для шаблонов и API.

В базе время всегда в UTC: показываем в поясе сервиса, отдаём в ISO 8601.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo


def from_iso(value: str | None) -> datetime | None:
    """ISO-строка из Remnawave → datetime с часовым поясом; None — мусор."""

    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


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


_BYTE_UNITS = ("Б", "КБ", "МБ", "ГБ", "ТБ")


def human_bytes(value: int | float | None) -> str:
    """Байты → «1.50 ГБ»; None и 0 → «0 Б»."""

    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        return "0 Б"

    index = 0
    while size >= 1024 and index < len(_BYTE_UNITS) - 1:
        size /= 1024
        index += 1

    if index == 0:
        return f"{int(size)} {_BYTE_UNITS[index]}"
    return f"{size:.2f} {_BYTE_UNITS[index]}"


def country_flag(code: str | None) -> str:
    """Код страны («NL») → эмодзи-флаг; пусто, если код непонятный."""

    text = (code or "").strip().upper()
    if len(text) != 2 or not text.isascii() or not text.isalpha():
        return ""
    return chr(0x1F1E6 - ord("A") + ord(text[0])) + chr(
        0x1F1E6 - ord("A") + ord(text[1])
    )


def money(value: object) -> str:
    """Decimal/число → «1 500 ₽»; нули после точки убираем."""

    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return "0 ₽"

    text = f"{amount:,.2f}".replace(",", " ")
    if text.endswith(".00"):
        text = text[:-3]
    return f"{text} ₽"
