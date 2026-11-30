"""Информационное сообщение админа для кабинета.

Одно сообщение на всех: админ пишет его в админке, пользователи видят
баннер сверху кабинета. Хранится одной строкой (id = 1), поэтому
«изменить» — это upsert, «удалить» — delete.
"""

from __future__ import annotations

from typing import Any

from app.db import Database

MAX_LENGTH = 2000


async def load(db: Database) -> dict[str, Any] | None:
    """Текущее сообщение или None."""

    row = await db.fetchrow("SELECT body, updated_at FROM announcement WHERE id = 1")
    return dict(row) if row is not None else None


async def save(db: Database, body: str, admin_telegram_id: int) -> dict[str, Any]:
    """Опубликовать или отредактировать сообщение."""

    text = body.strip()
    if not text:
        raise ValueError("Сообщение пустое")
    if len(text) > MAX_LENGTH:
        raise ValueError("Сообщение слишком длинное")

    row = await db.fetchrow(
        """
        INSERT INTO announcement (id, body, created_by, updated_at)
        VALUES (1, $1, $2, now())
        ON CONFLICT (id) DO UPDATE
           SET body = EXCLUDED.body,
               created_by = EXCLUDED.created_by,
               updated_at = now()
        RETURNING body, updated_at
        """,
        text,
        admin_telegram_id,
    )
    if row is None:
        raise RuntimeError("Сообщение не сохранено")
    return dict(row)


async def delete(db: Database) -> bool:
    """Убрать сообщение из кабинета."""

    deleted = await db.fetchval("DELETE FROM announcement WHERE id = 1 RETURNING TRUE")
    return bool(deleted)
