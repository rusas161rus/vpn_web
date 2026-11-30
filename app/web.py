"""Страницы кабинета: вход, кабинет, выход."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import discounts
from app.auth import COOKIE_SESSION, current_user, display_name
from app.formatting import to_local, tolocal_date
from app.security import token_hash
from app.templating import render

router = APIRouter(include_in_schema=False)


@router.get("/")
async def index() -> RedirectResponse:
    """Корень сайта — сразу форма входа, без промежуточной страницы."""

    return RedirectResponse("/login", status_code=303)


@router.get("/login", response_model=None)
async def login_page(request: Request) -> HTMLResponse | RedirectResponse:
    """Окно авторизации с логотипом."""

    if await current_user(request) is not None:
        return RedirectResponse("/cabinet", status_code=303)

    settings = request.app.state.settings
    return render(
        request,
        "login.html",
        # Кнопка активна только когда в .env есть BOT_USERNAME.
        {"login_ready": bool(settings.bot_username)},
    )


@router.get("/cabinet", response_model=None)
async def cabinet_page(request: Request) -> HTMLResponse | RedirectResponse:
    """Личный кабинет: кто вошёл, его скидки, вход в админку для админа."""

    settings = request.app.state.settings
    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    telegram_id = int(user["telegram_id"])
    timezone = settings.display_timezone
    db = request.app.state.db

    active = await discounts.active(db, telegram_id)
    rows = await discounts.history(db, telegram_id)

    return render(
        request,
        "cabinet.html",
        {
            "active_nav": "cabinet",
            "display_name": display_name(user),
            "telegram_id": telegram_id,
            "first_seen_at": to_local(user["first_seen_at"], timezone),
            "last_seen_at": to_local(user["last_seen_at"], timezone),
            "session_started_at": to_local(user["created_at"], timezone),
            "session_expires_at": to_local(user["expires_at"], timezone),
            "is_admin": settings.is_admin(telegram_id),
            "discount": _discount_card(active, timezone),
            "discount_history": [_discount_row(row, timezone) for row in rows],
        },
    )


@router.post("/logout")
async def logout(request: Request) -> RedirectResponse:
    """Выйти: удалить сессию в БД и cookie.

    POST, а не GET: SameSite=Lax не отправит cookie в межсайтовом POST,
    поэтому «разлогинить» пользователя чужой страницей не получится.
    """

    token = request.cookies.get(COOKIE_SESSION)
    if token:
        await request.app.state.db.delete_cabinet_session(token_hash(token))

    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_SESSION, path="/")
    return response


def _discount_card(
    discount: dict[str, Any] | None,
    timezone: str,
) -> dict[str, Any] | None:
    """Действующая скидка для карточки в кабинете."""

    if discount is None:
        return None
    return {
        "percent": discount["percent"],
        "reason": discount["reason"] or "персональная скидка",
        "expires": (
            tolocal_date(discount["expires_at"], timezone)
            if discount["expires_at"]
            else "без срока"
        ),
    }


def _discount_row(row: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Строка истории скидок в кабинете."""

    used_at = row["used_at"]
    expires_at = row["expires_at"]

    if used_at is not None:
        status = "использована"
    elif expires_at is not None and expires_at <= datetime.now(UTC):
        status = "истекла"
    else:
        status = "действует"

    return {
        "percent": row["percent"],
        "created_at": to_local(row["created_at"], timezone),
        "expires_at": tolocal_date(expires_at, timezone) if expires_at else "бессрочно",
        "used_at": to_local(used_at, timezone) if used_at else "—",
        "status": status,
    }
