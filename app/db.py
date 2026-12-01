"""PostgreSQL: пул соединений, миграции и проба живости.

Схема кабинета живёт отдельно от базы бота: это другой сервис и другая
ответственность. Миграции — нумерованные `.sql`, применяются при старте
под advisory lock, чтобы два контейнера не ломали схему одновременно.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from pathlib import Path
from typing import Any

import asyncpg

from app.config import Settings

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

# Свой ключ блокировки: миграции веба и бота друг другу не мешают.
MIGRATION_LOCK_KEY = 7710241


async def _init_connection(connection: asyncpg.Connection) -> None:
    """Отдавать jsonb как dict, а не строкой — меньше json.loads в коде."""

    await connection.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )


def build_ssl(mode: str) -> ssl.SSLContext | bool:
    """Преобразовать DB_SSLMODE в значение для asyncpg."""

    normalized = mode.strip().lower()
    if normalized in {"disable", "false", "off"}:
        return False
    if normalized in {"require", "true", "on", "prefer"}:
        # Канал шифруется, цепочка сертификатов не проверяется — как libpq require.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    if normalized in {"verify-ca", "verify-full"}:
        return ssl.create_default_context()
    raise ValueError(f"DB_SSLMODE: неизвестное значение {mode!r}")


class Database:
    """Пул соединений и служебные операции с БД."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        """Пул; обращение до start() — ошибка конфигурации, а не сетевой сбой."""

        if self._pool is None:
            raise RuntimeError("База не запущена: вызовите Database.start()")
        return self._pool

    async def start(self) -> None:
        """Подключиться и привести схему к актуальной версии."""

        await self._connect()
        await self.run_migrations()
        logger.info(
            "PostgreSQL подключён: %s:%s/%s",
            self._settings.db_host,
            self._settings.db_port,
            self._settings.db_name,
        )
        removed = await self.cleanup_auth_state()
        if any(removed.values()):
            logger.info("Просроченные сессии удалены: %s", removed)

    async def _connect(self) -> None:
        """Пять попыток с нарастающей паузой: база может стартовать позже."""

        attempts = 5
        for attempt in range(1, attempts + 1):
            try:
                self._pool = await asyncpg.create_pool(
                    dsn=self._settings.database_dsn,
                    min_size=self._settings.db_min_pool,
                    max_size=self._settings.db_max_pool,
                    ssl=build_ssl(self._settings.db_sslmode),
                    command_timeout=30,
                    init=_init_connection,
                )
                return
            except (OSError, asyncpg.PostgresError) as exc:
                if attempt == attempts:
                    raise
                logger.warning(
                    "PostgreSQL недоступен (%s/%s): %s",
                    attempt,
                    attempts,
                    exc,
                )
                await asyncio.sleep(2 * attempt)

    async def close(self) -> None:
        """Закрыть пул; повторный вызов безопасен."""

        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("Соединения с PostgreSQL закрыты")

    async def ping(self) -> bool:
        """Проверка живости БД для /healthz и HEALTHCHECK."""

        try:
            await self.pool.fetchval("SELECT 1")
        except Exception:
            logger.exception("Проверка PostgreSQL не удалась")
            return False
        return True

    async def run_migrations(self) -> None:
        """Применить отсутствующие .sql из migrations/ по возрастанию номера."""

        versions: dict[int, Path] = {}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = self._version_of(path)
            if version in versions:
                raise ValueError(
                    f"Дублируется номер миграции {version}: "
                    f"{versions[version].name} и {path.name}"
                )
            versions[version] = path

        async with self.pool.acquire() as connection:
            # Блокировка сессии: второй процесс ждёт, а не ломает схему.
            await connection.execute(
                "SELECT pg_advisory_lock($1::bigint)", MIGRATION_LOCK_KEY
            )
            try:
                await connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version    integer PRIMARY KEY,
                        name       text NOT NULL,
                        applied_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
                applied = {
                    row["version"]
                    for row in await connection.fetch(
                        "SELECT version FROM schema_migrations"
                    )
                }
                for version, path in sorted(versions.items()):
                    if version in applied:
                        continue
                    sql = path.read_text(encoding="utf-8")
                    async with connection.transaction():
                        await connection.execute(sql)
                        await connection.execute(
                            """
                            INSERT INTO schema_migrations (version, name)
                            VALUES ($1, $2)
                            """,
                            version,
                            path.name,
                        )
                    logger.info("Применена миграция %s", path.name)
            finally:
                await connection.execute(
                    "SELECT pg_advisory_unlock($1::bigint)", MIGRATION_LOCK_KEY
                )

    @staticmethod
    def _version_of(path: Path) -> int:
        """0001_core.sql → 1."""

        try:
            return int(path.name.split("_", 1)[0])
        except ValueError as exc:
            raise ValueError(
                f"Имя миграции должно начинаться с номера: {path.name}"
            ) from exc

    # --- Короткие обёртки, чтобы страницы и API не тащили пул в аргументах ---

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        """SELECT, который возвращает несколько строк."""

        return await self.pool.fetch(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        """SELECT, который возвращает одну строку или None."""

        return await self.pool.fetchrow(query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        """SELECT, который возвращает одно значение."""

        return await self.pool.fetchval(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        """INSERT/UPDATE/DELETE; возвращает строку-статус asyncpg."""

        return await self.pool.execute(query, *args)

    # --- Вход через Telegram: токены и сессии ---

    async def create_login_session(
        self,
        token_hash: str,
        browser_id: str,
        ttl_seconds: int,
    ) -> None:
        """Запомнить одноразовый токен входа, привязанный к браузеру."""

        await self.pool.execute(
            """
            INSERT INTO login_sessions (token_hash, browser_id, status, expires_at)
            VALUES ($1, $2, 'pending', now() + make_interval(secs => $3))
            """,
            token_hash,
            browser_id,
            ttl_seconds,
        )

    async def login_session(self, token_hash: str) -> dict[str, Any] | None:
        """Состояние входа по хешу токена; None — токена нет."""

        row = await self.pool.fetchrow(
            """
            SELECT browser_id, telegram_id, status,
                   expires_at <= now() AS expired
              FROM login_sessions
             WHERE token_hash = $1
            """,
            token_hash,
        )
        return dict(row) if row is not None else None

    async def expire_login_session(self, token_hash: str) -> None:
        """Пометить вход просроченным."""

        await self.pool.execute(
            "UPDATE login_sessions SET status = 'expired' WHERE token_hash = $1",
            token_hash,
        )

    async def confirm_login_session(self, token_hash: str, telegram_id: int) -> bool:
        """Подтвердить вход ботом; False — уже подтверждён или просрочен."""

        confirmed = await self.pool.fetchval(
            """
            UPDATE login_sessions
               SET status = 'confirmed', telegram_id = $2
             WHERE token_hash = $1
               AND status = 'pending'
               AND expires_at > now()
            RETURNING TRUE
            """,
            token_hash,
            telegram_id,
        )
        return bool(confirmed)

    async def take_login_session(self, token_hash: str) -> int | None:
        """Забрать подтверждённый вход и удалить его (токен одноразовый)."""

        telegram_id = await self.pool.fetchval(
            """
            DELETE FROM login_sessions
             WHERE token_hash = $1 AND status = 'confirmed'
            RETURNING telegram_id
            """,
            token_hash,
        )
        return int(telegram_id) if telegram_id is not None else None

    async def upsert_user(self, telegram_id: int, username: str | None) -> None:
        """Запомнить пользователя кабинета и обновить время последнего входа."""

        await self.pool.execute(
            """
            INSERT INTO users (telegram_id, username)
            VALUES ($1, $2)
            ON CONFLICT (telegram_id) DO UPDATE
               SET username     = COALESCE(EXCLUDED.username, users.username),
                   last_seen_at = now()
            """,
            telegram_id,
            username,
        )

    async def consent_given(self, telegram_id: int, version: str) -> bool:
        """Принял ли пользователь эту редакцию документов."""

        row = await self.pool.fetchrow(
            """
            SELECT 1 FROM web_consents
             WHERE telegram_id = $1 AND version = $2
            """,
            telegram_id,
            version,
        )
        return row is not None

    async def save_consent(self, telegram_id: int, version: str) -> None:
        """Записать согласие; повторное принятие обновляет дату."""

        await self.pool.execute(
            """
            INSERT INTO web_consents (telegram_id, version)
            VALUES ($1, $2)
            ON CONFLICT (telegram_id) DO UPDATE
               SET version = EXCLUDED.version,
                   accepted_at = now()
            """,
            telegram_id,
            version,
        )

    async def touch_user(self, telegram_id: int) -> None:
        """Обновить last_seen_at, но не чаще раза в 5 минут (запись на запрос)."""

        await self.pool.execute(
            """
            UPDATE users
               SET last_seen_at = now()
             WHERE telegram_id = $1
               AND last_seen_at < now() - interval '5 minutes'
            """,
            telegram_id,
        )

    async def create_cabinet_session(
        self,
        token_hash: str,
        telegram_id: int,
        ttl_seconds: int,
    ) -> None:
        """Сессия браузера после успешного входа."""

        await self.pool.execute(
            """
            INSERT INTO cabinet_sessions (token_hash, telegram_id, expires_at)
            VALUES ($1, $2, now() + make_interval(secs => $3))
            """,
            token_hash,
            telegram_id,
            ttl_seconds,
        )

    async def cabinet_session_user(self, token_hash: str) -> dict[str, Any] | None:
        """Пользователь по cookie сессии; None — сессии нет или она истекла.

        Псевдоним `profile`, а не `user`: `user` в PostgreSQL —
        зарезервированное слово, и `user.telegram_id` не разбирается.
        """

        row = await self.pool.fetchrow(
            """
            WITH active_session AS (
                UPDATE cabinet_sessions
                   SET last_used_at = now()
                 WHERE token_hash = $1 AND expires_at > now()
                RETURNING telegram_id, created_at, expires_at
            )
            SELECT profile.telegram_id,
                   profile.username,
                   profile.first_seen_at,
                   profile.last_seen_at,
                   active_session.created_at,
                   active_session.expires_at
              FROM active_session
              JOIN users AS profile
                ON profile.telegram_id = active_session.telegram_id
            """,
            token_hash,
        )
        return dict(row) if row is not None else None

    async def delete_cabinet_session(self, token_hash: str) -> None:
        """Выход из кабинета."""

        await self.pool.execute(
            "DELETE FROM cabinet_sessions WHERE token_hash = $1",
            token_hash,
        )

    async def cleanup_auth_state(self) -> dict[str, int]:
        """Удалить просроченные сессии при старте.

        Просроченные входные токены держим ещё час — чтобы разбирать
        проблемы по логам, а не гадать, куда пропала сессия.
        """

        async with self.pool.acquire() as connection, connection.transaction():
            logins = await connection.execute(
                """
                DELETE FROM login_sessions
                 WHERE expires_at < now() - interval '1 hour'
                """
            )
            cabinets = await connection.execute(
                "DELETE FROM cabinet_sessions WHERE expires_at < now()"
            )

        def deleted(result: str) -> int:
            try:
                return int(result.split()[-1])
            except (IndexError, ValueError):
                return 0

        return {"logins": deleted(logins), "cabinets": deleted(cabinets)}
