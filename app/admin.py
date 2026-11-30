"""Админка: скидки, флаги бота, пульс и журнал действий.

Доступ — только telegram_id из `ADMIN_TELEGRAM_IDS` и только с сессией
кабинета: отдельного пароля у админки нет. Все формы защищены CSRF-токеном.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import audit, botconfig, discounts
from app.auth import current_user, display_name
from app.formatting import parse_local, to_local, tolocal_date
from app.security import CSRF_COOKIE, same_token
from app.templating import render

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

# Сообщения после успешных действий: код в ссылке, текст здесь.
FLASH = {
    "flags": "Настройки бота сохранены.",
    "created": "Скидка создана.",
    "used": "Скидка отмечена использованной.",
    "deleted": "Скидка удалена.",
    "nothing": "Ничего не изменилось: скидка не найдена или уже погашена.",
}


def _denied(request: Request, message: str, status_code: int = 403) -> HTMLResponse:
    """Страница отказа: используется и для 403, и для ошибок формы."""

    return render(request, "error.html", {"message": message}, status_code=status_code)


async def require_admin(
    request: Request,
) -> tuple[dict[str, Any] | None, Response | None]:
    """Пользователь-админ либо готовый ответ (редирект на вход или 403)."""

    user = await current_user(request)
    if user is None:
        return None, RedirectResponse("/login", status_code=303)

    settings = request.app.state.settings
    if not settings.is_admin(int(user["telegram_id"])):
        logger.warning("Админка: отказ для telegram_id=%s", user["telegram_id"])
        return None, _denied(request, "Админка доступна только администраторам.")

    return user, None


def _csrf_ok(request: Request, submitted: str) -> bool:
    """Сверить скрытое поле формы с cookie (двойная отправка)."""

    cookie = request.cookies.get(CSRF_COOKIE) or ""
    return bool(cookie) and bool(submitted) and same_token(cookie, submitted)


def _to_int(value: str) -> int | None:
    """Разобрать число из формы без исключений."""

    try:
        return int((value or "").strip())
    except ValueError:
        return None


async def _stats(db: Any) -> dict[str, int]:
    """Счётчики для шапки админки."""

    row = await db.fetchrow(
        """
        SELECT (SELECT count(*) FROM users) AS users,
               (SELECT count(*) FROM discounts
                 WHERE used_at IS NULL
                   AND (expires_at IS NULL OR expires_at > now())) AS active_discounts,
               (SELECT count(*) FROM cabinet_sessions
                 WHERE expires_at > now()) AS sessions
        """
    )
    if row is None:
        return {"users": 0, "active_discounts": 0, "sessions": 0}
    return {key: int(row[key]) for key in ("users", "active_discounts", "sessions")}


@router.get("/admin", response_model=None)
async def dashboard(request: Request, ok: str = "") -> Response:
    """Сводка: счётчики, флаги бота, последний пульс, журнал."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    settings = request.app.state.settings
    db = request.app.state.db
    timezone = settings.display_timezone

    config = await botconfig.load(db)
    heartbeat = await botconfig.latest_heartbeat(db)
    entries = await audit.recent(db, 20)

    return render(
        request,
        "admin_dashboard.html",
        {
            "active_nav": "admin",
            "display_name": display_name(user),
            "is_admin": True,
            "stats": await _stats(db),
            "config": config,
            "config_updated_at": to_local(config["updated_at"], timezone),
            "heartbeat": heartbeat,
            "heartbeat_at": (
                to_local(heartbeat["received_at"], timezone) if heartbeat else "—"
            ),
            "entries": [
                {
                    "action": entry["action"],
                    "admin": entry["admin_telegram_id"],
                    "created_at": to_local(entry["created_at"], timezone),
                    "payload": entry["payload"],
                }
                for entry in entries
            ],
            "flash": FLASH.get(ok),
        },
    )


@router.post("/admin/flags")
async def update_flags(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    reissue: Annotated[str | None, Form()] = None,
    device_monitor: Annotated[str | None, Form()] = None,
    maintenance: Annotated[str | None, Form()] = None,
) -> Response:
    """Сохранить флаги бота: включённый флажок приходит в форме, выключенный — нет."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    flags = {
        "reissue": reissue is not None,
        "device_monitor": device_monitor is not None,
    }
    await botconfig.save(
        request.app.state.db,
        flags=flags,
        maintenance=maintenance is not None,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="bot.flags",
        payload={"flags": flags, "maintenance": maintenance is not None},
    )
    return RedirectResponse("/admin?ok=flags", status_code=303)


@router.get("/admin/discounts", response_model=None)
async def discounts_page(
    request: Request,
    ok: str = "",
    telegram_id: str = "",
) -> Response:
    """Список скидок и форма выдачи новой."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    return await _render_discounts(
        request, user, flash=FLASH.get(ok), telegram_id=telegram_id
    )


@router.post("/admin/discounts")
async def create_discount(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    telegram_id: Annotated[str, Form()] = "",
    percent: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
    expires_at: Annotated[str, Form()] = "",
) -> Response:
    """Выдать скидку: telegram_id, процент, причина, срок (необязателен)."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    settings = request.app.state.settings
    form = {
        "telegram_id": telegram_id.strip(),
        "percent": percent.strip(),
        "reason": reason.strip(),
        "expires_at": expires_at.strip(),
    }

    target = _to_int(telegram_id)
    if target is None or target <= 0:
        return await _render_discounts(
            request,
            user,
            error="Telegram ID — положительное число.",
            form=form,
            status_code=400,
        )

    percent_value = _to_int(percent)
    if percent_value is None or not 1 <= percent_value <= 100:
        return await _render_discounts(
            request,
            user,
            error="Процент — целое число от 1 до 100.",
            form=form,
            status_code=400,
        )

    expires = parse_local(expires_at, settings.display_timezone)
    if expires_at.strip() and expires is None:
        return await _render_discounts(
            request,
            user,
            error="Срок не разобран. Формат: 2026-12-31.",
            form=form,
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    await discounts.create(
        request.app.state.db,
        telegram_id=target,
        percent=percent_value,
        reason=form["reason"] or None,
        expires_at=expires,
        created_by=admin_id,
    )
    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="discount.create",
        payload={"telegram_id": target, "percent": percent_value},
    )
    return RedirectResponse("/admin/discounts?ok=created", status_code=303)


@router.post("/admin/discounts/{discount_id}/use")
async def use_discount(
    discount_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Отметить скидку использованной."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    if await discounts.mark_used(request.app.state.db, discount_id, admin_id):
        await audit.write(
            request.app.state.db,
            admin_telegram_id=admin_id,
            action="discount.use",
            payload={"discount_id": discount_id},
        )
        return RedirectResponse("/admin/discounts?ok=used", status_code=303)

    return RedirectResponse("/admin/discounts?ok=nothing", status_code=303)


@router.post("/admin/discounts/{discount_id}/delete")
async def delete_discount(
    discount_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить скидку (например, выданную по ошибке)."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    if await discounts.delete(request.app.state.db, discount_id):
        await audit.write(
            request.app.state.db,
            admin_telegram_id=admin_id,
            action="discount.delete",
            payload={"discount_id": discount_id},
        )
        return RedirectResponse("/admin/discounts?ok=deleted", status_code=303)

    return RedirectResponse("/admin/discounts?ok=nothing", status_code=303)


async def _render_discounts(
    request: Request,
    user: dict[str, Any],
    *,
    flash: str | None = None,
    error: str | None = None,
    form: dict[str, str] | None = None,
    telegram_id: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    """Общая отрисовка страницы скидок: и для GET, и для ошибок формы."""

    settings = request.app.state.settings
    timezone = settings.display_timezone
    db = request.app.state.db

    filter_id = _to_int(telegram_id) or None
    rows = await discounts.list_all(db, limit=100, telegram_id=filter_id)

    return render(
        request,
        "admin_discounts.html",
        {
            "active_nav": "discounts",
            "display_name": display_name(user),
            "is_admin": True,
            "rows": [_discount_row(row, timezone) for row in rows],
            "flash": flash,
            "error": error,
            "form": form
            or {"telegram_id": "", "percent": "", "reason": "", "expires_at": ""},
            "filter_id": filter_id or "",
            "now": datetime.now(UTC),
        },
        status_code=status_code,
    )


def _discount_row(row: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Строка таблицы скидок с готовыми строками дат и статусом."""

    used_at = row["used_at"]
    expires_at = row["expires_at"]

    if used_at is not None:
        status, status_key = "использована", "used"
    elif expires_at is not None and expires_at <= datetime.now(UTC):
        status, status_key = "истекла", "expired"
    else:
        status, status_key = "действует", "active"

    return {
        "id": row["id"],
        "telegram_id": row["telegram_id"],
        "percent": row["percent"],
        "source": row["source"],
        "reason": row["reason"] or "—",
        "created_at": to_local(row["created_at"], timezone),
        "expires_at": tolocal_date(expires_at, timezone) if expires_at else "бессрочно",
        "used_at": to_local(used_at, timezone) if used_at else "—",
        "status": status,
        "status_key": status_key,
        "active": status_key == "active",
    }
