"""Админка: программа лояльности — приглашённые и процент за человека."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from app import audit, loyalty
from app.admin import _csrf_ok, _denied, _to_int, require_admin
from app.auth import display_name
from app.formatting import money, to_local
from app.templating import render

router = APIRouter(include_in_schema=False)

FLASH = {
    "settings": "Параметры лояльности сохранены.",
    "added": "Приглашённый добавлен — скидка пересчитана.",
    "deleted": "Приглашение удалено.",
    "nothing": "Запись не найдена.",
}


@router.get("/admin/loyalty", response_model=None)
async def loyalty_page(request: Request, ok: str = "") -> Response:
    """Параметры программы, сводка по пригласившим и последние приглашения."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    return await _render(request, user, flash=FLASH.get(ok))


@router.post("/admin/loyalty/settings")
async def save_settings(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    percent: Annotated[str, Form()] = "",
    base_price: Annotated[str, Form()] = "",
) -> Response:
    """Процент за приглашённого и базовая цена подписки."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    percent_value = _to_int(percent)
    if percent_value is None or not 1 <= percent_value <= 100:
        return await _render(
            request,
            user,
            error="Процент за человека — целое число от 1 до 100.",
            status_code=400,
        )

    price = _to_money(base_price)
    if price is None or price < 0:
        return await _render(
            request,
            user,
            error="Базовая цена — число, например 1500.",
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    await loyalty.save_settings(
        db,
        percent_per_referral=percent_value,
        base_price=price,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="loyalty.settings",
        payload={"percent_per_referral": percent_value, "base_price": str(price)},
    )
    return RedirectResponse("/admin/loyalty?ok=settings", status_code=303)


@router.post("/admin/loyalty/referrals")
async def add_referral(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    referrer: Annotated[str, Form()] = "",
    invited: Annotated[str, Form()] = "",
    invited_name: Annotated[str, Form()] = "",
) -> Response:
    """Добавить приглашённого: скидка пригласившего вырастет на процент."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    referrer_id = _to_int(referrer)
    if referrer_id is None or referrer_id <= 0:
        return await _render(
            request,
            user,
            error="Telegram ID пригласившего — положительное число.",
            form={"referrer": referrer, "invited": invited, "name": invited_name},
            status_code=400,
        )

    invited_id = _to_int(invited) if invited.strip() else None
    if invited.strip() and (invited_id is None or invited_id <= 0):
        return await _render(
            request,
            user,
            error="Telegram ID приглашённого — положительное число или пусто.",
            form={"referrer": referrer, "invited": invited, "name": invited_name},
            status_code=400,
        )

    name = invited_name.strip() or None
    if invited_id is None and name is None:
        return await _render(
            request,
            user,
            error="Укажите Telegram ID или имя приглашённого.",
            form={"referrer": referrer, "invited": invited, "name": invited_name},
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    await loyalty.add(
        db,
        referrer_telegram_id=referrer_id,
        invited_telegram_id=invited_id,
        invited_name=name,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="loyalty.referral.add",
        payload={"referrer": referrer_id, "invited": invited_id},
    )
    return RedirectResponse("/admin/loyalty?ok=added", status_code=303)


@router.post("/admin/loyalty/referrals/{referral_id}/delete")
async def delete_referral(
    referral_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить приглашение — скидка уменьшится."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await loyalty.delete(db, referral_id):
        return RedirectResponse("/admin/loyalty?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="loyalty.referral.delete",
        payload={"referral_id": referral_id},
    )
    return RedirectResponse("/admin/loyalty?ok=deleted", status_code=303)


async def _render(
    request: Request,
    user: dict[str, Any],
    *,
    flash: str | None = None,
    error: str | None = None,
    form: dict[str, str] | None = None,
    status_code: int = 200,
):
    """Страница лояльности: и для GET, и для ошибок формы."""

    settings = request.app.state.settings
    timezone = settings.display_timezone
    db = request.app.state.db

    config = await loyalty.settings(db)
    summary = await loyalty.summary(db)
    recent = await loyalty.recent(db)

    return render(
        request,
        "admin_loyalty.html",
        {
            "active_nav": "loyalty",
            "display_name": display_name(user),
            "is_admin": True,
            "percent_per_referral": config["percent_per_referral"],
            "base_price": money(config["base_price"]),
            "updated_at": to_local(config["updated_at"], timezone),
            "rows": [
                {
                    "telegram_id": row["telegram_id"],
                    "username": row["username"] or "—",
                    "people": row["people"],
                    "percent": row["percent"],
                    "final_price": money(row["final_price"]),
                    "last_at": to_local(row["last_at"], timezone),
                }
                for row in summary
            ],
            "recent": [
                {
                    "id": row["id"],
                    "referrer": row["referrer_telegram_id"],
                    "invited": row["invited_telegram_id"],
                    "name": row["invited_name"] or "—",
                    "created_at": to_local(row["created_at"], timezone),
                }
                for row in recent
            ],
            "flash": flash,
            "error": error,
            "form": form or {"referrer": "", "invited": "", "name": ""},
        },
        status_code=status_code,
    )


def _to_money(value: str) -> Decimal | None:
    """Разобрать цену из формы: «1500», «1 500», «1500,50»."""

    text = (value or "").replace(" ", "").replace(",", ".").strip()
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
