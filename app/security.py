"""Токены и cookie: генерация, хеширование, сравнение.

В базе не хранится ни один токен в открытом виде — только sha256.
Утечка таблицы сессий тогда не даёт войти в кабинет.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

# Cookie с CSRF-токеном: значение дублируется в скрытом поле формы,
# они должны совпасть — чужая страница не сможет отправить форму за нас.
CSRF_COOKIE = "vpn_csrf"


def new_token(nbytes: int = 16) -> str:
    """Случайный токен hex: 16 байт → 32 символа."""

    return secrets.token_hex(nbytes)


def token_hash(token: str) -> str:
    """sha256 токена — то, что лежит в базе."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def same_token(left: str, right: str) -> bool:
    """Сравнение без утечки по времени."""

    return secrets.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def csrf_ok(request: Any, submitted: str) -> bool:
    """Сверить скрытое поле формы с cookie (двойная отправка)."""

    cookie = request.cookies.get(CSRF_COOKIE) or ""
    return bool(cookie) and bool(submitted) and same_token(cookie, submitted)
