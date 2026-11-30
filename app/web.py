"""Страницы кабинета: вход, кабинет, выход.

Кабинет читает данные из Remnawave (только чтение) и из своей БД
(скидки, сессии). Если панель не настроена или недоступна, страница
не падает: показывает подсказку.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import discounts, loyalty, traffic
from app.auth import COOKIE_SESSION, current_user, display_name
from app.formatting import (
    country_flag,
    from_iso,
    human_bytes,
    to_local,
    tolocal_date,
)
from app.remnawave import RemnawaveError
from app.security import token_hash
from app.templating import render

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

# Статусы Remnawave → человеческий текст и класс бейджа.
STATUSES = {
    "ACTIVE": ("активна", "active"),
    "EXPIRED": ("истекла", "expired"),
    "DISABLED": ("отключена", "expired"),
    "LIMITED": ("лимит исчерпан", "expired"),
}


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
    """Личный кабинет: подписка, устройства, сервера, скидки."""

    settings = request.app.state.settings
    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    telegram_id = int(user["telegram_id"])
    timezone = settings.display_timezone
    db = request.app.state.db
    panel = request.app.state.remnawave

    subscriptions: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    panel_error = False

    if panel.enabled:
        try:
            nodes = [_node(item) for item in await panel.nodes()]
            for raw in await panel.users_by_telegram_id(telegram_id):
                devices = await panel.devices(int(raw.get("id") or 0))
                subscriptions.append(_subscription(raw, devices, timezone))
        except RemnawaveError as exc:
            logger.warning("Remnawave недоступен: %s", exc)
            panel_error = True

    traffic_rows: list[dict[str, Any]] = []
    traffic_total = 0
    if subscriptions:
        points = await traffic.series_for_users(
            db,
            panel,
            [item["id"] for item in subscriptions],
            settings.traffic_days,
            timezone,
        )
        peak = max((point["bytes"] for point in points), default=0)
        traffic_rows = [
            {
                "date": point["day"].strftime("%d.%m"),
                "bytes": point["bytes"],
                "human": human_bytes(point["bytes"]),
            }
            for point in points
        ]
        traffic_total = sum(point["bytes"] for point in points)
        traffic_max = peak or 1
    else:
        traffic_max = 1

    active = await discounts.active(db, telegram_id)
    manual_rows = await discounts.history(db, telegram_id)
    usage_rows = await loyalty.usages(db, telegram_id=telegram_id, limit=20)

    history: list[tuple[datetime, dict[str, Any]]] = [
        (row["created_at"], _discount_row(row, timezone)) for row in manual_rows
    ]
    history += [(row["created_at"], _usage_row(row, timezone)) for row in usage_rows]
    history.sort(key=lambda item: item[0], reverse=True)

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
            "panel_configured": panel.enabled,
            "panel_error": panel_error,
            "subscriptions": subscriptions,
            "nodes": nodes,
            "traffic_rows": traffic_rows,
            "traffic_max": traffic_max,
            "traffic_total": human_bytes(traffic_total),
            "traffic_days": settings.traffic_days,
            "traffic_empty": traffic_total == 0,
            "discount": _discount_card(active, timezone),
            "discount_history": [item[1] for item in history],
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


def _subscription(
    raw: dict[str, Any],
    devices: list[dict[str, Any]],
    timezone: str,
) -> dict[str, Any]:
    """Подписка Remnawave → данные для карточки."""

    traffic = raw.get("userTraffic") or {}
    used = int(traffic.get("usedTrafficBytes") or 0)
    limit = int(raw.get("trafficLimitBytes") or 0)

    status = str(raw.get("status") or "").upper()
    status_text, status_key = STATUSES.get(
        status, (status.lower() or "неизвестно", "expired")
    )

    return {
        "id": int(raw.get("id") or 0),
        "name": str(raw.get("username") or "без имени"),
        "status": status_text,
        "status_key": status_key,
        "expires": to_local(from_iso(raw.get("expireAt")), timezone),
        "used": human_bytes(used),
        "limit": human_bytes(limit) if limit else "без лимита",
        # <progress max=100 value=...> — без inline-стилей, CSP не мешает.
        "percent": min(round(used / limit * 100), 100) if limit else 0,
        "has_limit": bool(limit),
        "devices": [_device(item, timezone) for item in devices],
    }


def _device(raw: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Устройство (HWID) → строка списка."""

    platform = " ".join(
        part for part in (raw.get("platform"), raw.get("osVersion")) if part
    )
    return {
        "name": str(raw.get("deviceModel") or platform or "Устройство"),
        "platform": platform or "—",
        "added": to_local(from_iso(raw.get("createdAt")), timezone),
    }


def _node(raw: dict[str, Any]) -> dict[str, Any]:
    """Нода → строка таблицы серверов."""

    stats = (raw.get("system") or {}).get("stats") or {}
    memory_used = int(stats.get("memoryUsed") or 0)
    memory_total = memory_used + int(stats.get("memoryFree") or 0)

    load_values = stats.get("loadAvg")
    load = None
    if isinstance(load_values, list) and load_values:
        try:
            load = float(load_values[0])
        except (TypeError, ValueError):
            load = None

    return {
        "name": str(raw.get("name") or raw.get("address") or "нода"),
        "flag": country_flag(raw.get("countryCode")),
        "online": bool(raw.get("isConnected")),
        "users": int(raw.get("usersOnline") or 0),
        "load": f"{load:.2f}" if load is not None else "—",
        "memory": (
            f"{human_bytes(memory_used)} / {human_bytes(memory_total)}"
            if memory_total
            else "—"
        ),
    }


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


def _usage_row(row: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Строка истории: реферальная скидка была применена."""

    created = to_local(row["created_at"], timezone)
    return {
        "percent": row["percent"],
        "created_at": created,
        "expires_at": "—",
        "used_at": created,
        "status": "использована",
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
