"""Журнал действий администраторов.

Сбой записи в журнал не должен ломать действие: админ нажал «сохранить»,
и это важнее, чем строка аудита.
"""

from __future__ import annotations

import logging
from typing import Any

from app.db import Database

logger = logging.getLogger(__name__)


async def write(
    db: Database,
    *,
    admin_telegram_id: int,
    action: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Записать действие админа."""

    try:
        await db.execute(
            """
            INSERT INTO admin_audit (admin_telegram_id, action, payload)
            VALUES ($1, $2, $3::jsonb)
            """,
            admin_telegram_id,
            action,
            payload or {},
        )
    except Exception:
        logger.exception("Не удалось записать событие аудита: %s", action)


async def recent(db: Database, limit: int = 20) -> list[dict[str, Any]]:
    """Последние действия — для админки."""

    rows = await db.fetch(
        """
        SELECT id, admin_telegram_id, action, payload, created_at
          FROM admin_audit
         ORDER BY id DESC
         LIMIT $1
        """,
        limit,
    )
    return [dict(row) for row in rows]
