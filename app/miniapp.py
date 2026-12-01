"""Проверка Telegram Mini App без обращения к боту.

Telegram подписывает `initData` ключом, производным от токена бота:
`secret = HMAC_SHA256("WebAppData", bot_token)`, затем
`hash = HMAC_SHA256(secret, data_check_string)`. Поэтому токен бота лежит
в `.env` веба — только для этой проверки, клиенту он не отдаётся.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qsl

# initData живёт ограниченно: старая строка — вероятный повтор.
MAX_AGE_SECONDS = 3600


def verify(
    init_data: str,
    bot_token: str,
    *,
    max_age: int = MAX_AGE_SECONDS,
) -> dict[str, Any] | None:
    """Проверить подпись и вернуть данные пользователя; None — не прошло."""

    if not init_data or not bot_token:
        return None

    values = dict(parse_qsl(init_data, keep_blank_values=True))
    signature = values.pop("hash", "")
    if not signature:
        return None

    check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return None

    try:
        auth_date = int(values.get("auth_date") or 0)
    except ValueError:
        return None
    if auth_date <= 0 or time.time() - auth_date > max_age:
        return None

    try:
        user = json.loads(values.get("user") or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(user, dict) or int(user.get("id") or 0) <= 0:
        return None
    return {"user": user, "auth_date": auth_date}
