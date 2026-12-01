"""Вход в кабинет через Telegram deep link.

Схема (бот не имеет входящих портов, токен бота остаётся на сервере A):

1. Браузер: `POST /api/v1/auth/telegram/start` → одноразовый токен + deep link.
2. Пользователь нажимает Start. Бот вызывает
   `POST /api/v1/auth/telegram/confirm` с Bearer-токеном.
3. Браузер опрашивает `GET /api/v1/auth/telegram/status`; при `confirmed`
   получает HttpOnly-cookie сессии и уходит в кабинет.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api import api_error, require_bot_token
from app.db import Database
from app.legal import TERMS_VERSION
from app.miniapp import verify as verify_miniapp
from app.ratelimit import SlidingWindow
from app.security import new_token, token_hash

logger = logging.getLogger(__name__)

# Cookie браузера: привязывает токен входа к тому же браузеру.
COOKIE_BROWSER = "vpn_browser"
# Cookie сессии кабинета.
COOKIE_SESSION = "vpn_session"

BROWSER_COOKIE_MAX_AGE = 365 * 24 * 3600

# Окно ограничителя: 10 запросов в минуту на IP (значение в .env).
RATE_WINDOW_SECONDS = 60

router = APIRouter()

# Ограничитель в памяти процесса: один uvicorn, один счётчик.
start_limiter = SlidingWindow()


class ConfirmPayload(BaseModel):
    """Что присылает бот при подтверждении входа."""

    token: str = Field(min_length=16, max_length=128)
    telegram_id: int = Field(gt=0)
    username: str | None = Field(default=None, max_length=64)


class MiniAppPayload(BaseModel):
    """Данные Mini App: строка initData и согласие с документами."""

    init_data: str = Field(min_length=1, max_length=8192)
    consent: bool = False


def get_db(request: Request) -> Database:
    """Пул из состояния приложения: один на весь процесс."""

    return request.app.state.db


def client_ip(request: Request) -> str:
    """IP клиента; за NPM приходит из X-Forwarded-For (uvicorn proxy-headers)."""

    return request.client.host if request.client else "unknown"


def display_name(user: dict[str, Any]) -> str:
    """Имя для шапки кабинета: @username, иначе «ID 123»."""

    username = user.get("username")
    if username:
        return f"@{username}"
    return f"ID {user['telegram_id']}"


async def current_user(request: Request) -> dict[str, Any] | None:
    """Пользователь кабинета по cookie сессии; None — не вошёл."""

    token = request.cookies.get(COOKIE_SESSION)
    if not token:
        return None

    db = get_db(request)
    user = await db.cabinet_session_user(token_hash(token))
    if user is not None:
        await db.touch_user(int(user["telegram_id"]))
    return user


@router.post("/api/v1/auth/telegram/start")
async def start_login(request: Request) -> JSONResponse:
    """Создать одноразовый токен входа и deep link в бота."""

    settings = request.app.state.settings
    db = get_db(request)

    if not settings.bot_username:
        return api_error(
            503,
            "login_disabled",
            "Вход через Telegram не настроен: в .env не заполнен BOT_USERNAME.",
        )

    allowed = start_limiter.allow(
        f"start:{client_ip(request)}",
        settings.login_rate_limit_per_minute,
        RATE_WINDOW_SECONDS,
    )
    if not allowed:
        return api_error(
            429,
            "too_many_requests",
            "Слишком много попыток входа. Подождите минуту.",
        )

    token = new_token()
    browser = request.cookies.get(COOKIE_BROWSER) or new_token()
    ttl = settings.login_token_ttl_minutes * 60
    await db.create_login_session(token_hash(token), browser, ttl)
    logger.info("Вход: создан токен входа (ip=%s)", client_ip(request))

    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    response = JSONResponse(
        {
            "token": token,
            "deep_link": f"https://t.me/{settings.bot_username}?start=web_{token}",
            "expires_at": expires_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    response.set_cookie(
        COOKIE_BROWSER,
        browser,
        max_age=BROWSER_COOKIE_MAX_AGE,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/api/v1/auth/telegram/status")
async def login_status(
    request: Request,
    token: Annotated[str, Query(min_length=16, max_length=128)],
) -> JSONResponse:
    """Статус входа. При `confirmed` выдаёт cookie сессии (однократно)."""

    settings = request.app.state.settings
    db = get_db(request)
    hashed = token_hash(token)

    session = await db.login_session(hashed)
    if session is None:
        return api_error(
            404,
            "not_found",
            "Сессия входа не найдена. Начните вход заново.",
        )

    browser = request.cookies.get(COOKIE_BROWSER) or ""
    if not secrets.compare_digest(session["browser_id"], browser):
        logger.warning("Вход: не совпал браузер (ip=%s)", client_ip(request))
        return api_error(
            403,
            "browser_mismatch",
            "Вход открыт в другом браузере или cookie отключены. "
            "Откройте кабинет по HTTPS и повторите.",
        )

    if session["status"] == "expired":
        return JSONResponse({"status": "expired"})

    if session["status"] == "pending":
        if session["expired"]:
            await db.expire_login_session(hashed)
            return JSONResponse({"status": "expired"})
        return JSONResponse({"status": "pending"})

    # confirmed: токен одноразовый, второй раз его уже не найти.
    telegram_id = await db.take_login_session(hashed)
    if telegram_id is None:
        return api_error(
            409,
            "conflict",
            "Вход уже подтверждён. Откройте кабинет.",
        )

    session_token = new_token(32)
    await db.create_cabinet_session(
        token_hash(session_token),
        telegram_id,
        settings.session_ttl_hours * 3600,
    )

    logger.info("Вход в кабинет: telegram_id=%s", telegram_id)
    response = JSONResponse({"status": "confirmed", "telegram_id": telegram_id})
    response.set_cookie(
        COOKIE_SESSION,
        session_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/api/v1/auth/miniapp")
async def miniapp_login(payload: MiniAppPayload, request: Request) -> JSONResponse:
    """Вход из Telegram Mini App: подпись initData проверяет сервер."""

    settings = request.app.state.settings
    db = get_db(request)

    if not settings.bot_token:
        return api_error(
            503,
            "miniapp_disabled",
            "Mini App не настроен: в .env не заполнен BOT_TOKEN.",
        )

    allowed = start_limiter.allow(
        f"miniapp:{client_ip(request)}",
        settings.login_rate_limit_per_minute,
        RATE_WINDOW_SECONDS,
    )
    if not allowed:
        return api_error(
            429,
            "too_many_requests",
            "Слишком много попыток входа. Подождите минуту.",
        )

    data = verify_miniapp(payload.init_data, settings.bot_token)
    if data is None:
        logger.warning("Mini App: подпись не прошла (ip=%s)", client_ip(request))
        return api_error(
            401,
            "invalid_init_data",
            "Данные Telegram не прошли проверку. Откройте приложение заново.",
        )

    telegram_id = int(data["user"]["id"])
    raw_username = data["user"].get("username")
    username = raw_username if isinstance(raw_username, str) else None
    await db.upsert_user(telegram_id, username)

    # Без согласия сессию не выдаём: сначала документы, потом кабинет.
    if payload.consent:
        await db.save_consent(telegram_id, TERMS_VERSION)
    elif not await db.consent_given(telegram_id, TERMS_VERSION):
        return api_error(
            403,
            "consent_required",
            "Нужно согласие с документами: отметьте оба пункта и продолжите.",
        )

    session_token = new_token(32)
    await db.create_cabinet_session(
        token_hash(session_token),
        telegram_id,
        settings.session_ttl_hours * 3600,
    )
    logger.info("Вход из Mini App: telegram_id=%s", telegram_id)

    response = JSONResponse({"status": "ok"})
    response.set_cookie(
        COOKIE_SESSION,
        session_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post(
    "/api/v1/auth/telegram/confirm",
    dependencies=[Depends(require_bot_token)],
    status_code=204,
)
async def confirm_login(payload: ConfirmPayload, request: Request) -> Response:
    """Подтверждение от бота: этот telegram_id действительно нажал Start."""

    db = get_db(request)
    hashed = token_hash(payload.token)

    session = await db.login_session(hashed)
    if session is None:
        return api_error(404, "not_found", "Сессия входа не найдена.")

    if session["expired"]:
        await db.expire_login_session(hashed)
        return api_error(410, "expired", "Срок действия входа истёк.")

    if session["status"] != "pending":
        return api_error(409, "conflict", "Этот вход уже подтверждён.")

    await db.upsert_user(payload.telegram_id, payload.username)
    if not await db.confirm_login_session(hashed, payload.telegram_id):
        return api_error(409, "conflict", "Этот вход уже подтверждён.")

    logger.info("Бот подтвердил вход: telegram_id=%s", payload.telegram_id)
    return Response(status_code=204)
