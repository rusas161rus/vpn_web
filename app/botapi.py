"""API для бота: скидка пользователя, конфигурация и пульс.

Все ручки закрыты Bearer-токеном `WEB_API_TOKEN`: это связь сервис-сервис,
браузер их не вызывает. Формат ответов — как в контракте (WEB_HANDOFF §4).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import botconfig, discounts
from app.api import require_bot_token
from app.formatting import iso_utc

router = APIRouter(
    prefix="/api/v1",
    dependencies=[Depends(require_bot_token)],
    include_in_schema=False,
)


class HeartbeatPayload(BaseModel):
    """Пульс бота: версия, счётчики и время отправки."""

    version: str = Field(default="unknown", max_length=32)
    subscriptions: int = Field(default=0, ge=0)
    active: int = Field(default=0, ge=0)
    outbox_failed: int = Field(default=0, ge=0)
    nodes_online: int = Field(default=0, ge=0)
    uptime_seconds: int = Field(default=0, ge=0)
    sent_at: datetime | None = None


@router.get("/discounts/by-telegram/{telegram_id}")
async def discount_by_telegram(
    request: Request,
    telegram_id: Annotated[int, Path(gt=0)],
) -> JSONResponse:
    """Действующая скидка. Нет скидки — тоже 200, чтобы бот не различал случаи."""

    discount = await discounts.active(request.app.state.db, telegram_id)
    if discount is None:
        return JSONResponse(
            {"telegram_id": telegram_id, "has_discount": False, "percent": 0}
        )

    return JSONResponse(
        {
            "telegram_id": telegram_id,
            "has_discount": True,
            "percent": discount["percent"],
            "expires_at": iso_utc(discount["expires_at"]),
            "reason": discount["reason"],
            "source": discount["source"],
        }
    )


@router.get("/bot/config")
async def bot_config(request: Request) -> JSONResponse:
    """Флаги бота и режим обслуживания для админки."""

    config = await botconfig.load(request.app.state.db)
    return JSONResponse(
        {
            "flags": config["flags"],
            "maintenance": config["maintenance"],
            "updated_at": iso_utc(config["updated_at"]),
        }
    )


@router.post("/bot/heartbeat", status_code=204)
async def heartbeat(payload: HeartbeatPayload, request: Request) -> Response:
    """Принять пульс бота; ответ — 204 без тела."""

    await botconfig.save_heartbeat(
        request.app.state.db,
        payload.model_dump(mode="json"),
    )
    return Response(status_code=204)
