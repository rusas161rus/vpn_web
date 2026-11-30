"""Общее для HTTP API: формат ошибок и проверка токена бота."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.security import same_token

logger = logging.getLogger(__name__)


def api_error(status_code: int, code: str, message: str) -> JSONResponse:
    """Ошибка в формате контракта: {"error": {"code", "message"}}."""

    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status_code,
    )


async def require_bot_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Пускать только бота по Bearer-токену из WEB_API_TOKEN.

    Пустой WEB_API_TOKEN — это осознанно выключенный API: 503, а не 401,
    чтобы в логах бота было видно «веб ещё не настроен».
    """

    expected = request.app.state.settings.web_api_token
    if not expected:
        raise HTTPException(status_code=503, detail="Web API выключен")

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Нужен Bearer-токен")

    if not same_token(authorization.removeprefix("Bearer "), expected):
        logger.warning("Web API: неверный Bearer-токен с %s", request.client)
        raise HTTPException(status_code=401, detail="Неверный токен")
