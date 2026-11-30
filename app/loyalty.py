"""Реферальная скидка: процент за каждого приглашённого.

Скидка суммируется: 10% × 8 человек = 80%. Процент за человека и базовая
цена настраиваются в админке, поэтому цифры можно менять без миграции.

Скидка из лояльности не хранится в `discounts`: она вычисляется из
количества приглашённых. Ручные скидки остаются отдельными строками,
и бот получает максимальную из двух.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.db import Database

DEFAULT_PERCENT = 10
DEFAULT_BASE_PRICE = Decimal("1500.00")
MAX_PERCENT = 100


async def settings(db: Database) -> dict[str, Any]:
    """Процент за приглашённого, базовая цена и время изменения."""

    row = await db.fetchrow(
        """
        SELECT percent_per_referral, base_price, updated_at
          FROM loyalty_settings
         WHERE singleton = TRUE
        """
    )
    if row is None:
        return {
            "percent_per_referral": DEFAULT_PERCENT,
            "base_price": DEFAULT_BASE_PRICE,
            "updated_at": None,
        }
    return {
        "percent_per_referral": int(row["percent_per_referral"]),
        "base_price": Decimal(str(row["base_price"])),
        "updated_at": row["updated_at"],
    }


async def save_settings(
    db: Database,
    *,
    percent_per_referral: int,
    base_price: Decimal,
    admin_telegram_id: int,
) -> None:
    """Сохранить параметры программы лояльности."""

    await db.execute(
        """
        UPDATE loyalty_settings
           SET percent_per_referral = $1,
               base_price = $2,
               updated_at = now(),
               updated_by = $3
         WHERE singleton = TRUE
        """,
        percent_per_referral,
        base_price,
        admin_telegram_id,
    )


async def count(db: Database, telegram_id: int) -> int:
    """Сколько человек пригласил пользователь (непогашенных)."""

    value = await db.fetchval(
        """
        SELECT count(*)
          FROM referrals
         WHERE referrer_telegram_id = $1
           AND redeemed_at IS NULL
        """,
        telegram_id,
    )
    return int(value or 0)


async def discount(db: Database, telegram_id: int) -> dict[str, Any] | None:
    """Скидка по приглашённым: процент, количество, итоговая цена."""

    config = await settings(db)
    people = await count(db, telegram_id)
    if people <= 0:
        return None

    percent = min(people * config["percent_per_referral"], MAX_PERCENT)
    base_price = config["base_price"]
    final_price = (base_price * (MAX_PERCENT - percent) / MAX_PERCENT).quantize(
        Decimal("0.01")
    )
    return {
        "percent": percent,
        "referrals": people,
        "base_price": base_price,
        "final_price": final_price,
    }


async def add(
    db: Database,
    *,
    referrer_telegram_id: int,
    invited_telegram_id: int | None,
    invited_name: str | None,
    admin_telegram_id: int,
) -> dict[str, Any]:
    """Добавить приглашённого: скидка пригласившего вырастет."""

    row = await db.fetchrow(
        """
        INSERT INTO referrals (
            referrer_telegram_id, invited_telegram_id, invited_name, created_by
        )
        VALUES ($1, $2, $3, $4)
        RETURNING id, referrer_telegram_id, invited_telegram_id,
                  invited_name, created_at
        """,
        referrer_telegram_id,
        invited_telegram_id,
        invited_name,
        admin_telegram_id,
    )
    if row is None:
        raise RuntimeError("Приглашение не создано")
    return dict(row)


async def delete(db: Database, referral_id: int) -> bool:
    """Удалить приглашение (и уменьшить скидку)."""

    deleted = await db.fetchval(
        "DELETE FROM referrals WHERE id = $1 RETURNING TRUE",
        referral_id,
    )
    return bool(deleted)


async def use(
    db: Database, telegram_id: int, admin_telegram_id: int
) -> dict[str, Any] | None:
    """Применить накопленную скидку.

    Записываем использование (история не пропадает), затем гасим текущие
    приглашения — скидка начинает копиться заново со следующего человека.
    """

    current = await discount(db, telegram_id)
    if current is None:
        return None

    row = await db.fetchrow(
        """
        INSERT INTO loyalty_usages (telegram_id, percent, referrals, created_by)
        VALUES ($1, $2, $3, $4)
        RETURNING id, telegram_id, percent, referrals, created_at
        """,
        telegram_id,
        current["percent"],
        current["referrals"],
        admin_telegram_id,
    )
    if row is None:
        raise RuntimeError("Применение скидки не записано")

    await db.execute(
        """
        UPDATE referrals
           SET redeemed_at = now(),
               redeemed_by = $2,
               usage_id = $3
         WHERE referrer_telegram_id = $1
           AND redeemed_at IS NULL
        """,
        telegram_id,
        admin_telegram_id,
        int(row["id"]),
    )
    return dict(row)


async def usages(
    db: Database,
    *,
    telegram_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """История применённых реферальных скидок."""

    rows = await db.fetch(
        """
        SELECT id, telegram_id, percent, referrals, created_at
          FROM loyalty_usages
         WHERE ($2::bigint IS NULL OR telegram_id = $2)
         ORDER BY id DESC
         LIMIT $1
        """,
        limit,
        telegram_id,
    )
    return [dict(row) for row in rows]


async def delete_usage(db: Database, usage_id: int) -> bool:
    """Удалить запись об использовании (например, отмечено по ошибке).

    Приглашения остаются погашенными: скидка уже была применена, и
    возвращать её задним числом — отдельное решение, а не побочный эффект.
    """

    deleted = await db.fetchval(
        "DELETE FROM loyalty_usages WHERE id = $1 RETURNING TRUE",
        usage_id,
    )
    return bool(deleted)


async def referrals_for(
    db: Database,
    telegram_id: int,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Кого пригласил человек: текущие приглашения, ещё не пошедшие в скидку."""

    rows = await db.fetch(
        """
        SELECT id, invited_telegram_id, invited_name, created_at
          FROM referrals
         WHERE referrer_telegram_id = $1
           AND redeemed_at IS NULL
         ORDER BY id DESC
         LIMIT $2
        """,
        telegram_id,
        limit,
    )
    return [dict(row) for row in rows]


async def recent(
    db: Database,
    limit: int = 50,
    include_redeemed: bool = False,
) -> list[dict[str, Any]]:
    """Приглашения: текущие или вместе с уже учтёнными в скидке.

    История показывает и погашенные приглашения — иначе после «Использована»
    пропадали бы данные приглашённого.
    """

    rows = await db.fetch(
        """
        SELECT id, referrer_telegram_id, invited_telegram_id,
               invited_name, created_at, redeemed_at, usage_id
          FROM referrals
         WHERE redeemed_at IS NULL OR $2::boolean
         ORDER BY id DESC
         LIMIT $1
        """,
        limit,
        include_redeemed,
    )
    return [dict(row) for row in rows]


async def summary(db: Database, limit: int = 50) -> list[dict[str, Any]]:
    """Сводка по пригласившим: сколько человек и какая скидка."""

    rows = await db.fetch(
        """
        SELECT referral.referrer_telegram_id,
               account.username,
               count(*) AS people,
               max(referral.created_at) AS last_at
          FROM referrals AS referral
          LEFT JOIN users AS account
            ON account.telegram_id = referral.referrer_telegram_id
         WHERE referral.redeemed_at IS NULL
         GROUP BY referral.referrer_telegram_id, account.username
         ORDER BY people DESC, referral.referrer_telegram_id
         LIMIT $1
        """,
        limit,
    )
    config = await settings(db)
    result: list[dict[str, Any]] = []
    for row in rows:
        people = int(row["people"])
        percent = min(people * config["percent_per_referral"], MAX_PERCENT)
        final_price = (
            config["base_price"] * (MAX_PERCENT - percent) / MAX_PERCENT
        ).quantize(Decimal("0.01"))
        result.append(
            {
                "telegram_id": int(row["referrer_telegram_id"]),
                "username": row["username"],
                "people": people,
                "percent": percent,
                "final_price": final_price,
                "last_at": row["last_at"],
            }
        )
    return result
