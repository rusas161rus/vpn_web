"""Общий рендер Jinja2: в каждом шаблоне есть название, год и CSRF-токен."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.responses import HTMLResponse

from app.security import CSRF_COOKIE

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
) -> HTMLResponse:
    """Отрисовать шаблон с базовым контекстом.

    `csrf` нужен всем формам: значение кладётся в скрытое поле и сверяется
    с cookie при POST (см. app/main.py и app/admin.py).
    """

    data: dict[str, Any] = {
        "app_name": request.app.state.settings.app_name,
        "year": datetime.now(UTC).year,
        "csrf": getattr(request.state, "csrf", ""),
        "is_admin": False,
        "csrf_cookie": CSRF_COOKIE,
    }
    data.update(context or {})
    return templates.TemplateResponse(request, name, data, status_code=status_code)
