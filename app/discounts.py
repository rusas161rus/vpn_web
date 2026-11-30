"""Скидки: действующая скидка клиента и управление из админки.

Одноразовость: пока `used_at IS NULL`, скидка «живая». Админ отмечает
использование, когда клиент оплатил продление, — после этого бот её
больше не предлагает, но она остаётся в истории кабинета.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app import loyalty
from app.db import Database


async def _manual_active(db: Database, telegram_id: int) -> dict[str, Any] | None:
    """Ручная скидка из админки (не реферальная)."""

    row = await db.fetchrow(
        """
        SELECT id, percent, source, reason, expires_at
          FROM discounts
         WHERE telegram_id = $1
           AND used_at IS NULL
           AND (expires_at IS NULL OR expires_at > now())
         ORDER BY percent DESC, created_at
         LIMIT 1
        """,
        telegram_id,
    )
    return dict(row) if row is not None else None


async def active(db: Database, telegram_id: int) -> dict[str, Any] | None:
    """Самая выгодная действующая скидка пользователя или None.

    Две независимые программы: ручная скидка из админки и реферальная
    (процент за приглашённого). Клиенту показываем ту, что больше;
    складывать их означало бы дарить больше, чем задумано.
    """

    manual = await _manual_active(db, telegram_id)
    referral = await loyalty.discount(db, telegram_id)

    if referral is not None and (
        manual is None or referral["percent"] > int(manual["percent"])
    ):
        return {
            "id": None,
            "percent": referral["percent"],
            "source": "loyalty",
            "reason": f"Приглашено человек: {referral['referrals']}",
            "expires_at": None,
        }

    return manual


async def history(
    db: Database, telegram_id: int, limit: int = 20
) -> list[dict[str, Any]]:
    """Все скидки пользователя: и действующие, и погашенные."""

    rows = await db.fetch(
        """
        SELECT id, percent, source, reason, expires_at, created_at, used_at
          FROM discounts
         WHERE telegram_id = $1
         ORDER BY created_at DESC
         LIMIT $2
        """,
        telegram_id,
        limit,
    )
    return [dict(row) for row in rows]


async def create(
    db: Database,
    *,
    telegram_id: int,
    percent: int,
    reason: str | None,
    expires_at: datetime | None,
    created_by: int,
) -> dict[str, Any]:
    """Выдать скидку вручную."""

    row = await db.fetchrow(
        """
        INSERT INTO discounts (telegram_id, percent, reason, expires_at, created_by)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING id, telegram_id, percent, source, reason,
                  created_at, expires_at, used_at
        """,
        telegram_id,
        percent,
        reason,
        expires_at,
        created_by,
    )
    if row is None:
        raise RuntimeError("Скидка не создана: INSERT не вернул строку")
    return dict(row)


async def list_all(
    db: Database,
    limit: int = 100,
    telegram_id: int | None = None,
) -> list[dict[str, Any]]:
    """Последние скидки для таблицы в админке (можно отфильтровать по клиенту)."""

    rows = await db.fetch(
        """
        SELECT id, telegram_id, percent, source, reason,
               created_at, expires_at, used_at
          FROM discounts
         WHERE ($2::bigint IS NULL OR telegram_id = $2)
         ORDER BY id DESC
         LIMIT $1
        """,
        limit,
        telegram_id,
    )
    return [dict(row) for row in rows]


async def mark_used(db: Database, discount_id: int, admin_id: int) -> bool:
    """Отметить скидку использованной; False — уже была отмечена."""

    updated = await db.fetchval(
        """
        UPDATE discounts
           SET used_at = now(), used_by = $2
         WHERE id = $1 AND used_at IS NULL
        RETURNING TRUE
        """,
        discount_id,
        admin_id,
    )
    return bool(updated)


async def delete(db: Database, discount_id: int) -> bool:
    """Удалить скидку; False — такой не было."""

    deleted = await db.fetchval(
        "DELETE FROM discounts WHERE id = $1 RETURNING TRUE",
        discount_id,
    )
    return bool(deleted)
