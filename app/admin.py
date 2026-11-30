"""Админка: скидки, флаги бота, пульс и журнал действий.

Доступ — только telegram_id из `ADMIN_TELEGRAM_IDS` и только с сессией
кабинета: отдельного пароля у админки нет. Все формы защищены CSRF-токеном.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import announcement, audit, botconfig, discounts, loyalty
from app.auth import current_user, display_name
from app.formatting import money, parse_local, to_local
from app.remnawave import RemnawaveError
from app.security import csrf_ok
from app.templating import render

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

# Сколько строк сводки и истории показываем сразу; остальные — по кнопке.
DISCOUNTS_PAGE = 10

# Журнал действий: только последние события, без раскрытия.
AUDIT_PAGE = 30

# Сколько минут после последнего запроса человек считается «онлайн».
ONLINE_WINDOW_MINUTES = 15

# Сообщения после успешных действий: код в ссылке, текст здесь.
FLASH = {
    "flags": "Настройки бота сохранены.",
    "settings": "Параметры лояльности сохранены.",
    "created": "Скидка создана.",
    "added": "Приглашённый добавлен — скидка пересчитана.",
    "used": "Скидка отмечена использованной.",
    "deleted": "Скидка удалена.",
    "referral_deleted": "Приглашение удалено.",
    "loyalty_used": "Скидка отмечена использованной — запись осталась в истории.",
    "usage_deleted": "Запись об использовании удалена.",
    "announcement_saved": "Сообщение в кабинете сохранено.",
    "announcement_deleted": "Сообщение убрано из кабинета.",
    "nothing": "Ничего не изменилось: запись не найдена или уже погашена.",
}

# Ошибки страниц, которые видит админ (код в ссылке, текст здесь).
ERRORS = {
    "announcement": "Сообщение пустое или длиннее 2000 символов.",
    "flags": "Флаги не сохранены: попробуйте ещё раз.",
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

    return csrf_ok(request, submitted)


def _to_int(value: str) -> int | None:
    """Разобрать число из формы без исключений."""

    try:
        return int((value or "").strip())
    except ValueError:
        return None


async def _stats(db: Any) -> dict[str, int]:
    """Счётчики для шапки админки.

    «Онлайн» — те, кто пользовался кабинетом последние 15 минут
    (`cabinet_sessions.last_used_at` обновляется при каждом запросе).
    """

    row = await db.fetchrow(
        """
        SELECT (SELECT count(*) FROM users) AS users,
               (SELECT count(*)
                  FROM (
                        SELECT telegram_id FROM discounts
                         WHERE used_at IS NULL
                           AND (expires_at IS NULL OR expires_at > now())
                        UNION
                        SELECT referrer_telegram_id FROM referrals
                         WHERE redeemed_at IS NULL
                       ) AS active) AS active_discounts,
               (SELECT count(*) FROM cabinet_sessions
                 WHERE expires_at > now()) AS sessions,
               (SELECT count(DISTINCT telegram_id) FROM cabinet_sessions
                 WHERE expires_at > now()
                   AND last_used_at > now()
                       - make_interval(mins => $1::int)) AS online
        """,
        ONLINE_WINDOW_MINUTES,
    )
    if row is None:
        return {"users": 0, "active_discounts": 0, "sessions": 0, "online": 0}
    return {
        key: int(row[key])
        for key in ("users", "active_discounts", "sessions", "online")
    }


@router.get("/admin", response_model=None)
async def dashboard(request: Request, ok: str = "", err: str = "") -> Response:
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
    current_announcement = await announcement.load(db)
    # Журнал — только последние события: страница не должна расти с каждым кликом.
    entries = await audit.recent(db, AUDIT_PAGE)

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
            "announcement": current_announcement,
            "announcement_updated_at": (
                to_local(current_announcement["updated_at"], timezone)
                if current_announcement
                else ""
            ),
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
            "error": ERRORS.get(err),
            "audit_page": AUDIT_PAGE,
        },
    )


@router.post("/admin/announcement")
async def save_announcement(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    text: Annotated[str, Form()] = "",
) -> Response:
    """Опубликовать или отредактировать сообщение для кабинета."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    try:
        await announcement.save(db, text, admin_id)
    except ValueError:
        return RedirectResponse("/admin?err=announcement", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="announcement.save",
        payload={"length": len(text.strip())},
    )
    return RedirectResponse("/admin?ok=announcement_saved", status_code=303)


@router.post("/admin/announcement/delete")
async def delete_announcement(
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Убрать сообщение из кабинета."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await announcement.delete(db):
        return RedirectResponse("/admin?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="announcement.delete",
    )
    return RedirectResponse("/admin?ok=announcement_deleted", status_code=303)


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
    rows_all: Annotated[int, Query(alias="rows")] = 0,
    history_all: Annotated[int, Query(alias="history")] = 0,
) -> Response:
    """Список скидок и форма выдачи новой."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    return await _render_discounts(
        request,
        user,
        flash=FLASH.get(ok),
        telegram_id=telegram_id,
        rows_all=bool(rows_all),
        history_all=bool(history_all),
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


@router.post("/admin/discounts/settings")
async def save_loyalty_settings(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    percent: Annotated[str, Form()] = "",
    base_price: Annotated[str, Form()] = "",
) -> Response:
    """Процент за приглашённого и базовая цена подписки."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    percent_value = _to_int(percent)
    if percent_value is None or not 1 <= percent_value <= 100:
        return await _render_discounts(
            request,
            user,
            error="Процент за человека — целое число от 1 до 100.",
            status_code=400,
        )

    price = _to_money(base_price)
    if price is None or price < 0:
        return await _render_discounts(
            request,
            user,
            error="Базовая цена — число, например 1500.",
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    await loyalty.save_settings(
        request.app.state.db,
        percent_per_referral=percent_value,
        base_price=price,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="loyalty.settings",
        payload={"percent_per_referral": percent_value, "base_price": str(price)},
    )
    return RedirectResponse("/admin/discounts?ok=settings", status_code=303)


@router.post("/admin/discounts/referrals")
async def add_referral(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    referrer: Annotated[str, Form()] = "",
    invited: Annotated[str, Form()] = "",
    invited_name: Annotated[str, Form()] = "",
) -> Response:
    """Добавить приглашённого: скидка пригласившего вырастет."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    referral_form = {
        "referrer": referrer.strip(),
        "invited": invited.strip(),
        "name": invited_name.strip(),
    }

    referrer_id = _to_int(referrer)
    if referrer_id is None or referrer_id <= 0:
        return await _render_discounts(
            request,
            user,
            error="Telegram ID пригласившего — положительное число.",
            referral_form=referral_form,
            status_code=400,
        )

    invited_id = _to_int(invited) if referral_form["invited"] else None
    if referral_form["invited"] and (invited_id is None or invited_id <= 0):
        return await _render_discounts(
            request,
            user,
            error="Telegram ID приглашённого — положительное число или пусто.",
            referral_form=referral_form,
            status_code=400,
        )

    name = referral_form["name"] or None
    if invited_id is None and name is None:
        return await _render_discounts(
            request,
            user,
            error="Укажите Telegram ID или имя приглашённого.",
            referral_form=referral_form,
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    await loyalty.add(
        request.app.state.db,
        referrer_telegram_id=referrer_id,
        invited_telegram_id=invited_id,
        invited_name=name,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="loyalty.referral.add",
        payload={"referrer": referrer_id, "invited": invited_id},
    )
    return RedirectResponse("/admin/discounts?ok=added", status_code=303)


@router.post("/admin/discounts/referrals/{referral_id}/delete")
async def delete_referral(
    referral_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить приглашение — скидка пригласившего уменьшится."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    if not await loyalty.delete(request.app.state.db, referral_id):
        return RedirectResponse("/admin/discounts?ok=nothing", status_code=303)

    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="loyalty.referral.delete",
        payload={"referral_id": referral_id},
    )
    return RedirectResponse("/admin/discounts?ok=referral_deleted", status_code=303)


@router.post("/admin/discounts/loyalty/{telegram_id}/use")
async def use_loyalty(
    telegram_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Применить накопленную реферальную скидку.

    Строка об использовании остаётся в истории, а приглашения гасятся:
    скидка начнёт копиться заново со следующего человека.
    """

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    used = await loyalty.use(request.app.state.db, telegram_id, admin_id)
    if used is None:
        return RedirectResponse("/admin/discounts?ok=nothing", status_code=303)

    await audit.write(
        request.app.state.db,
        admin_telegram_id=admin_id,
        action="loyalty.use",
        payload={
            "telegram_id": telegram_id,
            "percent": used["percent"],
            "referrals": used["referrals"],
        },
    )
    return RedirectResponse("/admin/discounts?ok=loyalty_used", status_code=303)


@router.post("/admin/discounts/loyalty/usages/{usage_id}/delete")
async def delete_loyalty_usage(
    usage_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить запись об использовании скидки (ошибочную отметку)."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None  # mypy: после проверки denied пользователь есть

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await loyalty.delete_usage(db, usage_id):
        return RedirectResponse("/admin/discounts?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="loyalty.usage.delete",
        payload={"usage_id": usage_id},
    )
    return RedirectResponse("/admin/discounts?ok=usage_deleted", status_code=303)


@router.get("/admin/loyalty")
async def loyalty_redirect() -> RedirectResponse:
    """Старая вкладка «Лояльность» теперь часть «Скидок»."""

    return RedirectResponse("/admin/discounts", status_code=303)


async def _render_discounts(
    request: Request,
    user: dict[str, Any],
    *,
    flash: str | None = None,
    error: str | None = None,
    form: dict[str, str] | None = None,
    referral_form: dict[str, str] | None = None,
    telegram_id: str = "",
    rows_all: bool = False,
    history_all: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    """Одна страница: параметры, выдача, приглашённые, сводка и история."""

    settings = request.app.state.settings
    timezone = settings.display_timezone
    db = request.app.state.db

    filter_id = _to_int(telegram_id) or None
    config = await loyalty.settings(db)
    manual = await discounts.list_all(db, limit=200, telegram_id=filter_id)
    referrals = await loyalty.recent(db, limit=200, include_redeemed=True)
    usages = await loyalty.usages(db, limit=200)
    summary = await _summary(db, config, limit=500)
    subscriptions = await _subscription_index(request)
    for row in summary:
        info = subscriptions.get(int(row["telegram_id"]))
        row["subscription_name"] = (info or {}).get("username") or row["username"]
        row["subscription_id"] = (info or {}).get("id") or "—"

    history = _history(
        manual,
        referrals,
        usages,
        config,
        timezone,
        _usage_invites(usages, referrals),
    )

    # Имя подписки и её id из панели — и у пригласившего, и у приглашённого.
    for event in history:
        info = subscriptions.get(int(event["telegram_id"]))
        event["subscription_name"] = (info or {}).get("username") or ""
        event["subscription_id"] = (info or {}).get("id") or ""

        invited_tg = event.get("invited_telegram_id")
        if invited_tg:
            invited_info = subscriptions.get(int(invited_tg)) or {}
            event["invited_subscription_name"] = invited_info.get("username") or ""
            event["invited_subscription_id"] = invited_info.get("id") or ""

        # У строки «лояльность» — свои приглашённые, которых она учла.
        for person in event.get("invited_people") or []:
            person_info = subscriptions.get(int(person["telegram_id"])) or {}
            person["subscription_name"] = person_info.get("username") or ""
            person["subscription_id"] = person_info.get("id") or ""

    if filter_id:
        summary = [row for row in summary if row["telegram_id"] == filter_id]
        history = [row for row in history if row["telegram_id"] == filter_id]

    rows_total = len(summary)
    history_total = len(history)
    if not rows_all:
        summary = summary[:DISCOUNTS_PAGE]
    if not history_all:
        history = history[:DISCOUNTS_PAGE]

    return render(
        request,
        "admin_discounts.html",
        {
            "active_nav": "discounts",
            "display_name": display_name(user),
            "is_admin": True,
            "percent_per_referral": config["percent_per_referral"],
            "base_price": money(config["base_price"]),
            "base_price_input": f"{config['base_price']:.2f}",
            "settings_updated_at": to_local(config["updated_at"], timezone),
            "rows": summary,
            "history": history,
            "rows_total": rows_total,
            "history_total": history_total,
            "rows_all": rows_all,
            "history_all": history_all,
            "page_size": DISCOUNTS_PAGE,
            "rows_href": _discounts_href(
                filter_id,
                rows_all=not rows_all,
                history_all=history_all,
            ),
            "history_href": _discounts_href(
                filter_id,
                rows_all=rows_all,
                history_all=not history_all,
            ),
            "flash": flash,
            "error": error,
            "form": form
            or {"telegram_id": "", "percent": "", "reason": "", "expires_at": ""},
            "referral_form": referral_form
            or {"referrer": "", "invited": "", "name": ""},
            "filter_id": filter_id or "",
        },
        status_code=status_code,
    )


def _discounts_href(
    telegram_id: int | None,
    *,
    rows_all: bool,
    history_all: bool,
) -> str:
    """Ссылка на страницу скидок: фильтр и раскрытые списки сохраняются."""

    params: dict[str, str] = {}
    if telegram_id:
        params["telegram_id"] = str(telegram_id)
    if rows_all:
        params["rows"] = "1"
    if history_all:
        params["history"] = "1"
    return "/admin/discounts" + (f"?{urlencode(params)}" if params else "")


async def _subscription_index(request: Request) -> dict[int, dict[str, Any]]:
    """Подписки панели по `telegram_id`: имя и id для сводки скидок.

    В нашей БД есть только логин веб-кабинета, а имя подписки живёт в
    Remnawave. Читаем один раз на страницу (кэш панели — 60 секунд);
    панель недоступна — сводка покажет прочерк, а не упадёт.
    """

    panel = request.app.state.remnawave
    if not panel.enabled:
        return {}

    try:
        users = await panel.users_stream()
    except RemnawaveError as exc:
        logger.warning("Remnawave недоступен для сводки скидок: %s", exc)
        return {}

    index: dict[int, dict[str, Any]] = {}
    for item in users:
        telegram_id = item.get("telegramId")
        if telegram_id is None:
            continue
        index[int(telegram_id)] = {
            "id": int(item.get("id") or 0),
            "username": str(item.get("username") or ""),
        }
    return index


async def _summary(
    db: Any,
    config: dict[str, Any],
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Сводка по людям: приглашённые, ручная скидка и итоговая цена."""

    referral_rows = await loyalty.summary(db, limit=limit)
    manual_rows = await discounts.list_all(db, limit=200)

    manual: dict[int, int] = {}
    for row in manual_rows:
        if row["used_at"] is not None:
            continue
        expires = row["expires_at"]
        if expires is not None and expires <= datetime.now(UTC):
            continue
        telegram_id = int(row["telegram_id"])
        manual[telegram_id] = max(manual.get(telegram_id, 0), int(row["percent"]))

    merged: dict[int, dict[str, Any]] = {}
    for row in referral_rows:
        telegram_id = int(row["telegram_id"])
        merged[telegram_id] = {
            "telegram_id": telegram_id,
            "username": row["username"] or "—",
            "people": row["people"],
            "referral_percent": row["percent"],
            "manual_percent": manual.get(telegram_id, 0),
            "last_at": row["last_at"],
        }

    for telegram_id, percent in manual.items():
        entry = merged.setdefault(
            telegram_id,
            {
                "telegram_id": telegram_id,
                "username": "—",
                "people": 0,
                "referral_percent": 0,
                "manual_percent": 0,
                "last_at": None,
            },
        )
        entry["manual_percent"] = max(int(entry["manual_percent"]), percent)

    result = []
    for item in merged.values():
        percent = max(int(item["referral_percent"]), int(item["manual_percent"]))
        price = config["base_price"] * (100 - percent) / 100
        item["percent"] = percent
        item["final_price"] = money(price)
        item["can_use"] = int(item["referral_percent"]) > 0
        result.append(item)

    return sorted(
        result,
        # Сначала те, кто пригласил кого-то недавно: «последние приглашённые».
        key=lambda row: (
            row["last_at"] is None,
            -(row["last_at"].timestamp() if row["last_at"] else 0),
            -row["percent"],
            -row["people"],
            row["telegram_id"],
        ),
    )


def _usage_invites(
    usages: list[dict[str, Any]],
    referrals: list[dict[str, Any]],
) -> dict[int, list[dict[str, Any]]]:
    """Какие приглашения вошли в каждую применённую скидку.

    Новые записи связаны через `usage_id`. У старых связи нет — подбираем
    по времени погашения (в пределах пяти минут), чтобы история не теряла
    приглашённых.
    """

    linked: dict[int, list[dict[str, Any]]] = {}
    for row in referrals:
        usage_id = row.get("usage_id")
        if usage_id and row["redeemed_at"] is not None:
            linked.setdefault(int(usage_id), []).append(row)

    unmatched = [
        row
        for row in referrals
        if row["redeemed_at"] is not None and not row.get("usage_id")
    ]
    for usage in sorted(usages, key=lambda item: item["created_at"]):
        usage_id = int(usage["id"])
        if usage_id in linked or not unmatched:
            continue
        matches = [
            row
            for row in unmatched
            if abs((row["redeemed_at"] - usage["created_at"]).total_seconds()) <= 300
        ]
        if matches:
            linked[usage_id] = matches
            matched = {id(row) for row in matches}
            unmatched = [row for row in unmatched if id(row) not in matched]
    return linked


def _history(
    manual: list[dict[str, Any]],
    referrals: list[dict[str, Any]],
    usages: list[dict[str, Any]],
    config: dict[str, Any],
    timezone: str,
    usage_invites: dict[int, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Общая история: дата, кто, что и на каком основании.

    Ручная скидка — одна строка на выдачу, приглашение — строка на человека,
    применение реферальной — строка «использована». Удаление убирает запись,
    поэтому вместо него есть «Использована»: история остаётся.
    """

    events: list[dict[str, Any]] = []

    for row in manual:
        status, status_key = _status(row)
        events.append(
            {
                "created": row["created_at"],
                "kind": "ручная",
                "kind_key": "manual",
                "telegram_id": int(row["telegram_id"]),
                "detail": f"{row['percent']}%",
                "basis": row["reason"] or "—",
                "status": status,
                "status_key": status_key,
                "id": row["id"],
                "active": status_key == "active",
            }
        )

    for row in referrals:
        # Погашенные приглашения показываем внутри строки «лояльность»:
        # отдельные строки были бы без действий и только путали.
        if row["redeemed_at"] is not None:
            continue
        invited = row["invited_name"] or (
            f"ID {row['invited_telegram_id']}" if row["invited_telegram_id"] else "—"
        )
        events.append(
            {
                "created": row["created_at"],
                "kind": "приглашение",
                "kind_key": "referral",
                "telegram_id": int(row["referrer_telegram_id"]),
                "detail": f"+{config['percent_per_referral']}%",
                "basis": invited,
                "invited_telegram_id": row["invited_telegram_id"],
                "invited_name": row["invited_name"],
                "status": "действует",
                "status_key": "active",
                "deletable": True,
                "id": row["id"],
                "active": False,
            }
        )

    for row in usages:
        people_rows = (usage_invites or {}).get(int(row["id"]), [])
        people = [
            {
                "telegram_id": int(person["invited_telegram_id"]),
                "name": person["invited_name"] or "",
            }
            for person in people_rows
            if person["invited_telegram_id"] is not None
        ][:3]
        events.append(
            {
                "created": row["created_at"],
                "kind": "лояльность",
                "kind_key": "loyalty",
                "telegram_id": int(row["telegram_id"]),
                "detail": f"−{row['percent']}%",
                "basis": f"{row['referrals']} приглашённых",
                "invited_people": people,
                "more_invited": max(len(people_rows) - len(people), 0),
                "status": "использована",
                "status_key": "used",
                "id": row["id"],
                "active": False,
            }
        )

    events.sort(key=lambda event: event["created"], reverse=True)
    for event in events:
        event["created_at"] = to_local(event.pop("created"), timezone)

    return events


def _status(row: dict[str, Any]) -> tuple[str, str]:
    """Статус ручной скидки: действует, использована, истекла."""

    used_at = row["used_at"]
    expires_at = row["expires_at"]

    if used_at is not None:
        return "использована", "used"
    if expires_at is not None and expires_at <= datetime.now(UTC):
        return "истекла", "expired"
    return "действует", "active"


def _to_money(value: str) -> Decimal | None:
    """Разобрать цену из формы: «1500», «1 500», «1500,50»."""

    text = (value or "").replace(" ", "").replace(",", ".").strip()
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
