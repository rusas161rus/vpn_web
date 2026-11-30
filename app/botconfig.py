"""Настройки и состояние бота: флаги из админки и последний пульс.

Флаги живут в БД кабинета, бот читает их через `GET /api/v1/bot/config`.
Значение по умолчанию — включено: если админка ничего не меняла,
функции бота работают как раньше.
"""

from __future__ import annotations

from typing import Any

from app.db import Database

DEFAULT_FLAGS: dict[str, bool] = {
    "reissue": True,
    "device_monitor": True,
}

KNOWN_FLAGS = tuple(DEFAULT_FLAGS)

# Сколько пульсов храним: история нужна только для графиков в админке.
HEARTBEAT_HISTORY = 500


async def load(db: Database) -> dict[str, Any]:
    """Флаги, режим обслуживания и время последнего изменения."""

    row = await db.fetchrow(
        """
        SELECT flags, maintenance, updated_at
          FROM bot_config
         WHERE singleton = TRUE
        """
    )
    if row is None:
        return {
            "flags": dict(DEFAULT_FLAGS),
            "maintenance": False,
            "updated_at": None,
        }

    stored = row["flags"] if isinstance(row["flags"], dict) else {}
    return {
        "flags": {**DEFAULT_FLAGS, **stored},
        "maintenance": bool(row["maintenance"]),
        "updated_at": row["updated_at"],
    }


async def save(
    db: Database,
    *,
    flags: dict[str, bool],
    maintenance: bool,
    admin_telegram_id: int,
) -> None:
    """Сохранить флаги (только известные имена) и режим обслуживания."""

    clean = {name: bool(flags.get(name, DEFAULT_FLAGS[name])) for name in KNOWN_FLAGS}
    await db.execute(
        """
        UPDATE bot_config
           SET flags = $1::jsonb,
               maintenance = $2,
               updated_at = now(),
               updated_by = $3
         WHERE singleton = TRUE
        """,
        clean,
        maintenance,
        admin_telegram_id,
    )


async def save_heartbeat(db: Database, payload: dict[str, Any]) -> None:
    """Записать пульс бота и подрезать историю."""

    await db.execute(
        """
        INSERT INTO bot_heartbeat (payload)
        VALUES ($1::jsonb)
        """,
        payload,
    )
    await db.execute(
        """
        DELETE FROM bot_heartbeat
         WHERE id < (SELECT max(id) - $1 FROM bot_heartbeat)
        """,
        HEARTBEAT_HISTORY,
    )


async def latest_heartbeat(db: Database) -> dict[str, Any] | None:
    """Последний пульс: payload и время получения."""

    row = await db.fetchrow(
        """
        SELECT payload, received_at
          FROM bot_heartbeat
         ORDER BY id DESC
         LIMIT 1
        """
    )
    if row is None:
        return None
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    return {"payload": payload, "received_at": row["received_at"]}
