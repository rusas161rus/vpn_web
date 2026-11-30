"""Админка: касса (доходы/расходы) и хостинги с оплатой."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import RedirectResponse, Response

from app import audit, cash
from app.admin import _csrf_ok, _denied, require_admin
from app.auth import display_name
from app.formatting import money
from app.templating import render

router = APIRouter(include_in_schema=False)

# Сколько операций показываем сразу; остальные — по кнопке.
OPERATIONS_PAGE = 10

# Подписи колонок, по которым можно сортировать.
SORT_LABELS = {
    "date": "Дата",
    "kind": "Тип",
    "amount": "Сумма",
    "category": "Категория",
    "source": "Источник",
}

FLASH = {
    "added": "Операция добавлена.",
    "deleted": "Операция удалена.",
    "hosting": "Хостинг добавлен.",
    "hosting_edited": "Хостинг обновлён.",
    "hosting_deleted": "Хостинг удалён.",
    "nothing": "Запись не найдена.",
}

# Сколько дней до оплаты считаем «скоро».
SOON_DAYS = 7


@router.get("/admin/cash", response_model=None)
async def cash_page(
    request: Request,
    ok: str = "",
    months: int = 0,
    sort: str = "date",
    direction: Annotated[str, Query(alias="dir")] = "desc",
    show_all: Annotated[int, Query(alias="all")] = 0,
) -> Response:
    """Касса: итоги, операции и хостинги."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    flash = FLASH.get(ok)
    if ok == "paid":
        flash = (
            f"Оплата отмечена: расход в кассе, срок продлён на {months} мес."
            if months > 1
            else "Оплата отмечена: расход в кассе, срок продлён на месяц."
        )

    return await _render(
        request,
        user,
        flash=flash,
        sort=sort if sort in cash.SORT_FIELDS else "date",
        direction=direction if direction in cash.DIRECTIONS else "desc",
        show_all=bool(show_all),
    )


@router.post("/admin/cash")
async def add_transaction(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    kind: Annotated[str, Form()] = cash.KIND_INCOME,
    occurred_on: Annotated[str, Form()] = "",
    amount: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "",
    source: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
) -> Response:
    """Добавить доход или расход."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    form = {
        "kind": kind,
        "occurred_on": occurred_on,
        "amount": amount,
        "category": category,
        "source": source,
        "note": note,
    }

    if kind not in cash.KINDS:
        return await _render(
            request,
            user,
            error="Тип операции: доход или расход.",
            form=form,
            status_code=400,
        )

    value = _to_money(amount)
    if value is None or value <= 0:
        return await _render(
            request,
            user,
            error="Сумма — положительное число, например 1500.",
            form=form,
            status_code=400,
        )

    when = _to_date(occurred_on) or _today(request)
    admin_id = int(user["telegram_id"])
    db = request.app.state.db

    await cash.add_transaction(
        db,
        kind=kind,
        occurred_on=when,
        amount=value,
        category=category.strip() or None,
        source=source.strip() or None,
        note=note.strip() or None,
        admin_telegram_id=admin_id,
    )
    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.transaction.add",
        payload={"kind": kind, "amount": str(value), "category": category},
    )
    return RedirectResponse("/admin/cash?ok=added", status_code=303)


@router.post("/admin/cash/{transaction_id}/delete")
async def delete_transaction(
    transaction_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить операцию."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await cash.delete_transaction(db, transaction_id):
        return RedirectResponse("/admin/cash?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.transaction.delete",
        payload={"transaction_id": transaction_id},
    )
    return RedirectResponse("/admin/cash?ok=deleted", status_code=303)


@router.post("/admin/cash/hostings")
async def add_hosting(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    location: Annotated[str, Form()] = "",
    price_month: Annotated[str, Form()] = "",
    paid_until: Annotated[str, Form()] = "",
) -> Response:
    """Добавить хостинг: цена за месяц и дата оплаты."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    if not name.strip():
        return await _render(
            request, user, error="Название хостинга обязательно.", status_code=400
        )

    price = _to_money(price_month)
    if price is None or price < 0:
        return await _render(
            request,
            user,
            error="Цена за месяц — число, например 999.",
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    await cash.add_hosting(
        db,
        name=name.strip(),
        location=location.strip() or None,
        price_month=price,
        paid_until=_to_date(paid_until),
        admin_telegram_id=admin_id,
    )
    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.hosting.add",
        payload={"name": name.strip(), "price_month": str(price)},
    )
    return RedirectResponse("/admin/cash?ok=hosting", status_code=303)


@router.post("/admin/cash/hostings/{hosting_id}/edit")
async def edit_hosting(
    hosting_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    location: Annotated[str, Form()] = "",
    price_month: Annotated[str, Form()] = "",
    paid_until: Annotated[str, Form()] = "",
) -> Response:
    """Изменить хостинг: цена могла вырасти, а удалять и заводить заново — нет."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    if not name.strip():
        return await _render(
            request, user, error="Название хостинга обязательно.", status_code=400
        )

    price = _to_money(price_month)
    if price is None or price < 0:
        return await _render(
            request,
            user,
            error="Цена за месяц — число, например 999.",
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    updated = await cash.update_hosting(
        db,
        hosting_id,
        name=name.strip(),
        location=location.strip() or None,
        price_month=price,
        paid_until=_to_date(paid_until),
    )
    if not updated:
        return RedirectResponse("/admin/cash?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.hosting.edit",
        payload={
            "hosting_id": hosting_id,
            "name": name.strip(),
            "price_month": str(price),
        },
    )
    return RedirectResponse("/admin/cash?ok=hosting_edited", status_code=303)


@router.post("/admin/cash/hostings/{hosting_id}/pay")
async def pay_hosting(
    hosting_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
    months: Annotated[int, Form()] = 1,
) -> Response:
    """Оплатить хостинг: расход в кассу и продление на выбранный срок."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    if not 1 <= months <= 12:
        return await _render(
            request,
            user,
            error="Срок продления — от 1 до 12 месяцев.",
            status_code=400,
        )

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await cash.pay_hosting(db, hosting_id, admin_id, months):
        return RedirectResponse("/admin/cash?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.hosting.pay",
        payload={"hosting_id": hosting_id, "months": months},
    )
    return RedirectResponse(f"/admin/cash?ok=paid&months={months}", status_code=303)


@router.post("/admin/cash/hostings/{hosting_id}/delete")
async def delete_hosting(
    hosting_id: int,
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Удалить хостинг из учёта."""

    user, denied = await require_admin(request)
    if denied is not None:
        return denied
    assert user is not None

    if not _csrf_ok(request, csrf):
        return _denied(request, "Форма устарела. Обновите страницу и повторите.")

    admin_id = int(user["telegram_id"])
    db = request.app.state.db
    if not await cash.delete_hosting(db, hosting_id):
        return RedirectResponse("/admin/cash?ok=nothing", status_code=303)

    await audit.write(
        db,
        admin_telegram_id=admin_id,
        action="cash.hosting.delete",
        payload={"hosting_id": hosting_id},
    )
    return RedirectResponse("/admin/cash?ok=hosting_deleted", status_code=303)


async def _render(
    request: Request,
    user: dict[str, Any],
    *,
    flash: str | None = None,
    error: str | None = None,
    form: dict[str, str] | None = None,
    sort: str = "date",
    direction: str = "desc",
    show_all: bool = False,
    status_code: int = 200,
):
    """Страница кассы: и для GET, и для ошибок формы."""

    db = request.app.state.db

    totals = await cash.totals(db)
    total_operations = await cash.count_transactions(db)
    operations = await cash.transactions(
        db,
        limit=None if show_all else OPERATIONS_PAGE,
        sort=sort,
        direction=direction,
    )
    hostings = await cash.hostings(db)
    today = _today(request)

    hosting_rows = []
    monthly = Decimal("0")
    for row in hostings:
        price = Decimal(str(row["price_month"]))
        if row["active"]:
            monthly += price
        hosting_rows.append(
            {
                "id": row["id"],
                "name": row["name"],
                "location": row["location"] or "—",
                "location_value": row["location"] or "",
                "price_month": money(price),
                # Для формы и JS — число без знака валюты.
                "price_value": f"{price:.2f}",
                "price_year": money(price * 12),
                "paid_until": _date_text(row["paid_until"]),
                "paid_until_value": (
                    row["paid_until"].isoformat()
                    if isinstance(row["paid_until"], date)
                    else ""
                ),
                "status": _hosting_status(row["paid_until"], today),
            }
        )

    return render(
        request,
        "admin_cash.html",
        {
            "active_nav": "cash",
            "display_name": display_name(user),
            "is_admin": True,
            "totals": {
                "income": money(totals["income"]),
                "expense": money(totals["expense"]),
                "balance": money(totals["balance"]),
                "income_avg": money(totals["income_avg"]),
                "expense_avg": money(totals["expense_avg"]),
                "months": totals["months"],
            },
            "operations": [
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "kind_label": cash.KINDS.get(row["kind"], row["kind"]),
                    "occurred_on": _date_text(row["occurred_on"]),
                    "amount": money(row["amount"]),
                    "category": row["category"] or "—",
                    "source": row["source"] or "—",
                    "note": row["note"] or "—",
                }
                for row in operations
            ],
            "hostings": hosting_rows,
            "monthly_total": money(monthly),
            "yearly_total": money(monthly * 12),
            "categories": cash.CATEGORIES,
            "kinds": cash.KINDS,
            "today": today.isoformat(),
            "flash": flash,
            "error": error,
            "show_all": show_all,
            "page_size": OPERATIONS_PAGE,
            "operations_total": total_operations,
            "sort_links": _sort_links(sort, direction, show_all),
            "expand_href": _cash_href(sort, direction, all_rows=True),
            "collapse_href": _cash_href(sort, direction, all_rows=False),
            "form": form
            or {
                "kind": cash.KIND_INCOME,
                "occurred_on": today.isoformat(),
                "amount": "",
                "category": "",
                "source": "",
                "note": "",
            },
        },
        status_code=status_code,
    )


def _sort_links(
    sort: str,
    direction: str,
    show_all: bool,
) -> dict[str, dict[str, Any]]:
    """Ссылки в заголовках: клик по активной колонке меняет направление."""

    links: dict[str, dict[str, Any]] = {}
    for key, label in SORT_LABELS.items():
        active = key == sort
        arrow = ""
        if active:
            arrow = " ↑" if direction == "asc" else " ↓"
        next_direction = "asc" if active and direction == "desc" else "desc"
        links[key] = {
            "href": _cash_href(key, next_direction, all_rows=show_all),
            "label": label + arrow,
            "active": active,
        }
    return links


def _cash_href(sort: str, direction: str, *, all_rows: bool) -> str:
    """Собрать ссылку на кассу с сортировкой и режимом показа."""

    params = {"sort": sort, "dir": direction}
    if all_rows:
        params["all"] = "1"
    return "/admin/cash?" + urlencode(params)


def _today(request: Request) -> date:
    """Сегодняшняя дата в поясе кабинета (МСК), а не UTC."""

    timezone = request.app.state.settings.display_timezone
    return datetime.now(ZoneInfo(timezone)).date()


def _to_date(value: str) -> date | None:
    """Разобрать дату из формы (`2026-12-31`)."""

    text = (value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _to_money(value: str) -> Decimal | None:
    """Разобрать сумму: «1500», «1 500», «1500,50»."""

    text = (value or "").replace(" ", "").replace(",", ".").strip()
    if not text:
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _date_text(value: object) -> str:
    """Дата из базы → «31.12.2026»."""

    if value is None:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    return str(value)


def _hosting_status(paid_until: object, today: date) -> str:
    """Статус оплаты хостинга: просрочен, скоро, оплачен."""

    if not isinstance(paid_until, date):
        return "не оплачен"
    if paid_until < today:
        return "просрочен"
    if paid_until <= today + timedelta(days=SOON_DAYS):
        return "скоро оплата"
    return "оплачен"
