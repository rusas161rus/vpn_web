"""Проверка живости контейнера: доступна ли база.

Запускается из HEALTHCHECK образа. Миграции здесь не выполняются:
это быстрая проба, а не второй экземпляр приложения.
"""

from __future__ import annotations

import asyncio
import sys

import asyncpg

from app.config import Settings
from app.db import build_ssl


async def check() -> None:
    settings = Settings()  # type: ignore[call-arg]
    connection = await asyncpg.connect(
        dsn=settings.database_dsn,
        ssl=build_ssl(settings.db_sslmode),
        timeout=5,
    )
    try:
        await connection.fetchval("SELECT 1")
    finally:
        await connection.close()


def main() -> int:
    try:
        asyncio.run(check())
    except Exception as exc:  # noqa: BLE001 - healthcheck обязан вернуть код
        print(f"healthcheck failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
