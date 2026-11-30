"""Страницы кабинета.

Шаг 1: главная переадресует на форму входа, вход пока статический.
Шаг 2 добавит сюда deep link и проверку статуса сессии.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.templating import templates

router = APIRouter(include_in_schema=False)


@router.get("/")
async def index() -> RedirectResponse:
    """Корень сайта — сразу форма входа, без промежуточной страницы."""

    return RedirectResponse("/login", status_code=303)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    """Окно авторизации с логотипом."""

    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "app_name": request.app.state.settings.app_name,
            "year": datetime.now(UTC).year,
            "login_ready": False,
        },
    )
