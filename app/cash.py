"""Касса: доходы, расходы, остаток и хостинги с оплатой.

Остаток не хранится отдельным полем: он всегда считается как
сумма доходов минус сумма расходов. Так не бывает «расхождений»
между балансом и историей операций.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.db import Database

KIND_INCOME = "income"
KIND_EXPENSE = "expense"
KINDS = {KIND_INCOME: "Доход", KIND_EXPENSE: "Расход"}

CATEGORIES = (
    "покупка подписки",
    "пожертвование",
    "проценты на остаток",
    "пополнение хостинга",
    "прочее",
)

# Поля, по которым можно сортировать операции, и направления.
SORT_FIELDS = ("date", "kind", "amount", "category", "source")
DIRECTIONS = ("asc", "desc")


async def add_transaction(
    db: Database,
    *,
    kind: str,
    occurred_on: date,
    amount: Decimal,
    category: str | None,
    source: str | None,
    note: str | None,
    admin_telegram_id: int,
) -> dict[str, Any]:
    """Записать приход или расход."""

    row = await db.fetchrow(
        """
        INSERT INTO cash_transactions (
            kind, occurred_on, amount, category, source, note, created_by
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING id, kind, occurred_on, amount, category, source, note, created_at
        """,
        kind,
        occurred_on,
        amount,
        category,
        source,
        note,
        admin_telegram_id,
    )
    if row is None:
        raise RuntimeError("Операция не записана")
    return dict(row)


async def delete_transaction(db: Database, transaction_id: int) -> bool:
    """Удалить операцию (например, ошибочную)."""

    deleted = await db.fetchval(
        "DELETE FROM cash_transactions WHERE id = $1 RETURNING TRUE",
        transaction_id,
    )
    return bool(deleted)


async def transactions(
    db: Database,
    limit: int | None = 10,
    sort: str = "date",
    direction: str = "desc",
) -> list[dict[str, Any]]:
    """Операции с сортировкой по белому списку полей.

    Поле и направление передаются параметрами в `CASE`, а не подставляются
    в текст запроса: так нет ни f-строк, ни риска инъекции. `LIMIT NULL`
    в PostgreSQL означает «без ограничения» — так показываем все строки.
    """

    rows = await db.fetch(
        """
        SELECT id, kind, occurred_on, amount, category, source, note, created_at
          FROM cash_transactions
         ORDER BY
               CASE WHEN $2 = 'date' AND $3 = 'asc' THEN occurred_on END ASC NULLS LAST,
               CASE WHEN $2 = 'date' AND $3 = 'desc' THEN occurred_on END DESC NULLS LAST,
               CASE WHEN $2 = 'kind' AND $3 = 'asc' THEN kind END ASC NULLS LAST,
               CASE WHEN $2 = 'kind' AND $3 = 'desc' THEN kind END DESC NULLS LAST,
               CASE WHEN $2 = 'amount' AND $3 = 'asc' THEN amount END ASC NULLS LAST,
               CASE WHEN $2 = 'amount' AND $3 = 'desc' THEN amount END DESC NULLS LAST,
               CASE WHEN $2 = 'category' AND $3 = 'asc' THEN category END ASC NULLS LAST,
               CASE WHEN $2 = 'category' AND $3 = 'desc' THEN category END DESC NULLS LAST,
               CASE WHEN $2 = 'source' AND $3 = 'asc' THEN source END ASC NULLS LAST,
               CASE WHEN $2 = 'source' AND $3 = 'desc' THEN source END DESC NULLS LAST,
               id DESC
         LIMIT $1::int
        """,
        limit,
        sort,
        direction,
    )
    return [dict(row) for row in rows]


async def count_transactions(db: Database) -> int:
    """Сколько операций всего — для «Показать все» под таблицей."""

    value = await db.fetchval("SELECT count(*) FROM cash_transactions")
    return int(value or 0)


async def totals(db: Database) -> dict[str, Any]:
    """Итоги: за всё время, в среднем за месяц и остаток.

    Среднее — это сумма за всё время, делённая на число месяцев, в которых
    были операции. Так цифра не зависит от того, полный месяц или только
    начался, и не показывает «пиковый» месяц.
    """

    row = await db.fetchrow(
        """
        SELECT coalesce(sum(amount) FILTER (WHERE kind = 'income'), 0) AS income,
               coalesce(sum(amount) FILTER (WHERE kind = 'expense'), 0) AS expense,
               count(DISTINCT date_trunc('month', occurred_on)) AS months
          FROM cash_transactions
        """
    )

    income = Decimal(str(row["income"])) if row else Decimal("0")
    expense = Decimal(str(row["expense"])) if row else Decimal("0")
    months = int(row["months"]) if row else 0
    if months:
        income_avg = (income / months).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        expense_avg = (expense / months).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    else:
        income_avg = Decimal("0.00")
        expense_avg = Decimal("0.00")

    return {
        "income": income,
        "expense": expense,
        "balance": income - expense,
        "income_avg": income_avg,
        "expense_avg": expense_avg,
        "months": months,
    }


async def hostings(db: Database) -> list[dict[str, Any]]:
    """Все хостинги: сначала активные, потом по имени."""

    rows = await db.fetch(
        """
        SELECT id, name, location, price_month, paid_until, active, note
          FROM hostings
         ORDER BY active DESC, name
        """
    )
    return [dict(row) for row in rows]


async def add_hosting(
    db: Database,
    *,
    name: str,
    location: str | None,
    price_month: Decimal,
    paid_until: date | None,
    admin_telegram_id: int,
) -> dict[str, Any]:
    """Добавить хостинг с ценой за месяц."""

    row = await db.fetchrow(
        """
        INSERT INTO hostings (name, location, price_month, paid_until)
        VALUES ($1, $2, $3, $4)
        RETURNING id, name, location, price_month, paid_until, active
        """,
        name,
        location,
        price_month,
        paid_until,
    )
    if row is None:
        raise RuntimeError("Хостинг не добавлен")
    return dict(row)


async def delete_hosting(db: Database, hosting_id: int) -> bool:
    """Удалить хостинг из учёта (история платежей остаётся в кассе)."""

    deleted = await db.fetchval(
        "DELETE FROM hostings WHERE id = $1 RETURNING TRUE",
        hosting_id,
    )
    return bool(deleted)


async def pay_hosting(
    db: Database,
    hosting_id: int,
    admin_telegram_id: int,
    months: int = 1,
) -> bool:
    """Отметить оплату: расход в кассу и «оплачен до» + N месяцев.

    Продлеваем от сегодняшнего дня (или от текущего срока, если он позже),
    чтобы ранняя оплата не «съедала» уже оплаченные дни.
    """

    if not 1 <= months <= 12:
        raise ValueError("Срок продления — от 1 до 12 месяцев")

    row = await db.fetchrow(
        """
        SELECT id, name, price_month, paid_until
          FROM hostings
         WHERE id = $1
        """,
        hosting_id,
    )
    if row is None:
        return False

    await db.execute(
        """
        UPDATE hostings
           SET paid_until = greatest(
                   coalesce(paid_until, current_date),
                   current_date
               ) + make_interval(months => $2::int)
         WHERE id = $1
        """,
        hosting_id,
        months,
    )

    amount = Decimal(str(row["price_month"])) * months
    note = (
        f"Оплата хостинга {row['name']} за {months} мес."
        if months > 1
        else f"Оплата хостинга {row['name']}"
    )
    await db.execute(
        """
        INSERT INTO cash_transactions (
            kind, occurred_on, amount, category, source, note, created_by
        )
        VALUES ('expense', current_date, $1, 'пополнение хостинга', $2, $3, $4)
        """,
        amount,
        row["name"],
        note,
        admin_telegram_id,
    )
    return True


async def update_hosting(
    db: Database,
    hosting_id: int,
    *,
    name: str,
    location: str | None,
    price_month: Decimal,
    paid_until: date | None,
) -> bool:
    """Изменить хостинг: название, локацию, цену и срок оплаты."""

    updated = await db.fetchval(
        """
        UPDATE hostings
           SET name = $2,
               location = $3,
               price_month = $4,
               paid_until = $5
         WHERE id = $1
        RETURNING TRUE
        """,
        hosting_id,
        name,
        location,
        price_month,
        paid_until,
    )
    return bool(updated)
