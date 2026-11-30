"""Страницы кабинета: вход, кабинет, выход."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import COOKIE_SESSION, current_user
from app.formatting import to_local
from app.security import token_hash
from app.templating import templates

router = APIRouter(include_in_schema=False)


def _year() -> int:
    """Год для подвала: считаем по UTC, чтобы не зависеть от пояса сервера."""

    return datetime.now(UTC).year


@router.get("/")
async def index() -> RedirectResponse:
    """Корень сайта — сразу форма входа, без промежуточной страницы."""

    return RedirectResponse("/login", status_code=303)


@router.get("/login", response_model=None)
async def login_page(request: Request) -> HTMLResponse | RedirectResponse:
    """Окно авторизации с логотипом."""

    settings = request.app.state.settings
    if await current_user(request) is not None:
        return RedirectResponse("/cabinet", status_code=303)

    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "app_name": settings.app_name,
            "year": _year(),
            # Кнопка активна только когда в .env есть BOT_USERNAME.
            "login_ready": bool(settings.bot_username),
        },
    )


@router.get("/cabinet", response_model=None)
async def cabinet_page(request: Request) -> HTMLResponse | RedirectResponse:
    """Главная страница кабинета: пока только подтверждение входа."""

    settings = request.app.state.settings
    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    timezone = settings.display_timezone
    display_name = _display_name(user)

    return templates.TemplateResponse(
        request,
        "cabinet.html",
        {
            "app_name": settings.app_name,
            "year": _year(),
            "display_name": display_name,
            "telegram_id": user["telegram_id"],
            "first_seen_at": to_local(user["first_seen_at"], timezone),
            "last_seen_at": to_local(user["last_seen_at"], timezone),
            "session_started_at": to_local(user["created_at"], timezone),
            "session_expires_at": to_local(user["expires_at"], timezone),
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


def _display_name(user: dict[str, Any]) -> str:
    """Имя в шапке кабинета: @username, иначе «ID 123»."""

    username = user.get("username")
    if username:
        return f"@{username}"
    return f"ID {user['telegram_id']}"
