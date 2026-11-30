"""Логин и пароль для входа в кабинет без Telegram.

Пароль хранится как scrypt-хеш с индивидуальной солью (stdlib, без новых
зависимостей). Открытый пароль не сохраняется и не логируется. Логин
нормализуется в нижний регистр: `Ivan` и `ivan` — один аккаунт.

Учётная запись не отдельная: она привязана к `telegram_id`, поэтому
бот по-прежнему не знает про пароли, а скидки и подписка — те же.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from typing import Any

from app.db import Database

logger = logging.getLogger(__name__)

LOGIN_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
MIN_PASSWORD = 8
MAX_PASSWORD = 128

# Параметры scrypt: ~16 МБ памяти и ~50 мс — достаточно для веб-входа.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


def normalize_login(value: str) -> str:
    """Логин без пробелов и в нижнем регистре."""

    return (value or "").strip().lower()


def login_error(login: str) -> str | None:
    """Проверить формат логина; None — всё хорошо."""

    if not LOGIN_RE.match(login):
        return "Логин: 3–32 символа, латиница, цифры, точка, дефис или подчёркивание."
    return None


def password_error(password: str) -> str | None:
    """Проверить длину пароля."""

    if len(password) < MIN_PASSWORD:
        return f"Пароль — не короче {MIN_PASSWORD} символов."
    if len(password) > MAX_PASSWORD:
        return "Пароль слишком длинный (больше 128 символов)."
    return None


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """Пароль → (хеш, соль). Соль генерируется, если не передана."""

    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("utf-8"),
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    return digest.hex(), salt


def verify_password(password: str, salt: str, expected: str) -> bool:
    """Сравнить пароль с сохранённым хешем без утечки по времени."""

    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, expected)


async def get_by_login(db: Database, login: str) -> dict[str, Any] | None:
    """Учётная запись по логину (для проверки занятости и входа)."""

    row = await db.fetchrow(
        """
        SELECT telegram_id, login, password_hash, password_salt
          FROM web_credentials
         WHERE login = $1
        """,
        normalize_login(login),
    )
    return dict(row) if row is not None else None


async def get_for_user(db: Database, telegram_id: int) -> dict[str, Any] | None:
    """Логин пользователя и время изменения (без хеша и соли)."""

    row = await db.fetchrow(
        """
        SELECT login, updated_at
          FROM web_credentials
         WHERE telegram_id = $1
        """,
        telegram_id,
    )
    return dict(row) if row is not None else None


async def set_credentials(
    db: Database,
    *,
    telegram_id: int,
    login: str,
    password: str,
) -> None:
    """Создать или обновить логин и пароль (через upsert по telegram_id)."""

    password_hash, salt = hash_password(password)
    await db.execute(
        """
        INSERT INTO web_credentials (
            telegram_id, login, password_hash, password_salt
        )
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (telegram_id) DO UPDATE
           SET login         = EXCLUDED.login,
               password_hash = EXCLUDED.password_hash,
               password_salt = EXCLUDED.password_salt,
               updated_at    = now()
        """,
        telegram_id,
        normalize_login(login),
        password_hash,
        salt,
    )


async def delete(db: Database, telegram_id: int) -> bool:
    """Убрать вход по паролю: останется только Telegram."""

    deleted = await db.fetchval(
        "DELETE FROM web_credentials WHERE telegram_id = $1 RETURNING TRUE",
        telegram_id,
    )
    return bool(deleted)


async def authenticate(db: Database, login: str, password: str) -> int | None:
    """Проверить логин и пароль; None — не подошли.

    Для несуществующего логина всё равно считаем хеш: иначе по времени
    ответа можно узнать, какие логины зарегистрированы.
    """

    row = await get_by_login(db, login)
    if row is None:
        verify_password(password, "0" * 32, "0" * 64)
        return None

    if not verify_password(
        password, str(row["password_salt"]), str(row["password_hash"])
    ):
        return None
    return int(row["telegram_id"])
