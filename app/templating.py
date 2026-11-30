"""Общий рендер Jinja2: в каждом шаблоне есть название, год и CSRF-токен."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.responses import HTMLResponse

from app.legal import TERMS_UPDATED, TERMS_VERSION, accepted
from app.security import CSRF_COOKIE

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _asset_version() -> str:
    """Короткий хеш статики: он в ссылке, поэтому браузер не залипнет
    на старом CSS после обновления контейнера.
    """

    digest = hashlib.sha256()
    for path in sorted(STATIC_DIR.iterdir()):
        if path.is_file():
            digest.update(path.name.encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()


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
        "asset_version": ASSET_VERSION,
        # Баннер согласия: показываем, пока не принята текущая редакция.
        "terms_accepted": accepted(request),
        "terms_version": TERMS_VERSION,
        "terms_updated": TERMS_UPDATED,
        "legal": {
            "entity": request.app.state.settings.legal_entity,
            "inn": request.app.state.settings.legal_inn,
            "address": request.app.state.settings.legal_address,
            "email": request.app.state.settings.legal_email,
        },
    }
    data.update(context or {})
    return templates.TemplateResponse(request, name, data, status_code=status_code)
