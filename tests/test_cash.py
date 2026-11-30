"""Касса: страница, валидация операций и оплата хостинга.

SQL кассы здесь подменяется заглушками: синтаксис запросов проверяет
tests/test_sql.py, а на сервере они уже работают с настоящей базой.
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import cash
from conftest import FakeDatabase


def csrf(client: TestClient) -> str:
    client.get("/admin/cash")
    return client.cookies.get("vpn_csrf") or ""


@pytest.fixture
def cash_stubs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Заглушки чтения кассы: итоги, операции, хостинги."""

    captured: dict[str, Any] = {}

    async def totals(db: Any) -> dict[str, Any]:
        return {
            "income": Decimal("5000"),
            "expense": Decimal("1000"),
            "balance": Decimal("4000"),
            "income_avg": Decimal("2000"),
            "expense_avg": Decimal("500"),
            "months": 2,
        }

    async def transactions(
        db: Any,
        limit: int | None = 10,
        sort: str = "date",
        direction: str = "desc",
    ) -> list[dict[str, Any]]:
        captured["list"] = {"limit": limit, "sort": sort, "direction": direction}
        rows = [
            {
                "id": index,
                "kind": "income",
                "occurred_on": date(2026, 11, 30),
                "amount": Decimal("1500"),
                "category": "покупка подписки",
                "source": None,
                "note": None,
                "created_at": None,
            }
            for index in range(1, 26)
        ]
        return rows if limit is None else rows[:limit]

    async def count_transactions(db: Any) -> int:
        return 25

    async def hostings(db: Any) -> list[dict[str, Any]]:
        return [
            {
                "id": 9,
                "name": "firstvds.ru",
                "location": "Москва",
                "price_month": Decimal("999"),
                "paid_until": date(2026, 12, 1),
                "active": True,
                "note": None,
            }
        ]

    async def add_transaction(db: Any, **kwargs: Any) -> dict[str, Any]:
        captured["transaction"] = kwargs
        return {}

    async def pay_hosting(
        db: Any,
        hosting_id: int,
        admin_id: int,
        months: int = 1,
    ) -> bool:
        captured["paid"] = {"id": hosting_id, "months": months}
        return True

    async def update_hosting(db: Any, hosting_id: int, **kwargs: Any) -> bool:
        captured["updated"] = {"id": hosting_id, **kwargs}
        return True

    monkeypatch.setattr(cash, "totals", totals)
    monkeypatch.setattr(cash, "transactions", transactions)
    monkeypatch.setattr(cash, "count_transactions", count_transactions)
    monkeypatch.setattr(cash, "hostings", hostings)
    monkeypatch.setattr(cash, "add_transaction", add_transaction)
    monkeypatch.setattr(cash, "pay_hosting", pay_hosting)
    monkeypatch.setattr(cash, "update_hosting", update_hosting)
    return captured


def test_page_shows_totals_and_hostings(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash")

    assert page.status_code == 200
    assert "4 000 ₽" in page.text
    assert "firstvds.ru" in page.text
    assert "11 988 ₽" in page.text  # 999 × 12


def test_add_transaction(
    logged_client: TestClient,
    fake_db: FakeDatabase,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash",
        data={
            "csrf": csrf(logged_client),
            "kind": "income",
            "occurred_on": "2026-11-30",
            "amount": "1 500",
            "category": "покупка подписки",
            "source": "",
            "note": "продление",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    transaction = cash_stubs["transaction"]
    assert transaction["amount"] == Decimal("1500.00")
    assert transaction["occurred_on"] == date(2026, 11, 30)
    assert transaction["kind"] == "income"
    assert fake_db.audit[-1]["action"] == "cash.transaction.add"


def test_add_transaction_validates_amount(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash",
        data={
            "csrf": csrf(logged_client),
            "kind": "income",
            "occurred_on": "2026-11-30",
            "amount": "-5",
        },
    )

    assert response.status_code == 400
    assert "положительное число" in response.text


def test_add_transaction_requires_csrf(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash",
        data={"kind": "income", "occurred_on": "2026-11-30", "amount": "100"},
    )

    assert response.status_code == 403


def test_pay_hosting(
    logged_client: TestClient,
    fake_db: FakeDatabase,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash/hostings/9/pay",
        data={"csrf": csrf(logged_client), "months": "6"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=paid&months=6")
    assert cash_stubs["paid"] == {"id": 9, "months": 6}
    assert fake_db.audit[-1]["action"] == "cash.hosting.pay"
    assert fake_db.audit[-1]["payload"]["months"] == 6


def test_pay_hosting_validates_months(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash/hostings/9/pay",
        data={"csrf": csrf(logged_client), "months": "13"},
    )

    assert response.status_code == 400
    assert "от 1 до 12" in response.text


def test_edit_hosting(
    logged_client: TestClient,
    fake_db: FakeDatabase,
    cash_stubs: dict[str, Any],
) -> None:
    response = logged_client.post(
        "/admin/cash/hostings/9/edit",
        data={
            "csrf": csrf(logged_client),
            "name": "firstvds.ru",
            "location": "Москва",
            "price_month": "1 250",
            "paid_until": "2027-03-01",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=hosting_edited")
    assert cash_stubs["updated"]["id"] == 9
    assert cash_stubs["updated"]["price_month"] == Decimal("1250.00")
    assert cash_stubs["updated"]["paid_until"] == date(2027, 3, 1)
    assert fake_db.audit[-1]["action"] == "cash.hosting.edit"


def test_cash_page_has_dialogs(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash")

    assert 'id="extend-dialog"' in page.text
    assert 'id="hosting-dialog"' in page.text
    assert "data-extend" in page.text
    assert "data-edit-host" in page.text
    assert "cash.js" in page.text


def test_non_admin_cannot_open_cash(
    fake_db: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app
    from conftest import login, make_settings

    app = create_app(  # type: ignore[arg-type]
        make_settings(admin_telegram_ids="999"),
        database=fake_db,
    )
    with TestClient(app) as client:
        login(client)
        response = client.get("/admin/cash")

    assert response.status_code == 403


class CashDB:
    """Заглушка БД для проверки суммы и срока продления."""

    def __init__(self, hosting: dict[str, Any]) -> None:
        self.hosting = hosting
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any]:
        return self.hosting

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append((sql, args))


def test_pay_hosting_multiplies_price_and_months() -> None:
    import asyncio

    db = CashDB(
        {
            "id": 9,
            "name": "firstvds.ru",
            "price_month": Decimal("999"),
            "paid_until": None,
        }
    )

    assert asyncio.run(cash.pay_hosting(db, 9, 123456789, 6))

    update_sql, update_args = db.executed[0]
    assert "make_interval" in update_sql
    assert update_args == (9, 6)

    insert_args = db.executed[1][1]
    assert insert_args[0] == Decimal("5994")
    assert "6 мес." in insert_args[2]


def test_pay_hosting_rejects_wrong_months() -> None:
    import asyncio

    import pytest

    db = CashDB(
        {"id": 9, "name": "x", "price_month": Decimal("999"), "paid_until": None}
    )

    with pytest.raises(ValueError):
        asyncio.run(cash.pay_hosting(db, 9, 1, 0))


def test_operations_limited_to_ten(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash")

    assert cash_stubs["list"]["limit"] == 10
    assert "Показаны 10 из 25" in page.text
    assert "Показать все" in page.text


def test_operations_show_all(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash?all=1")

    assert cash_stubs["list"]["limit"] is None
    assert "Свернуть до 10" in page.text


def test_operations_sort(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash?sort=amount&dir=asc")

    assert cash_stubs["list"]["sort"] == "amount"
    assert cash_stubs["list"]["direction"] == "asc"
    assert "Сумма ↑" in page.text


def test_operations_sort_falls_back_to_date(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    logged_client.get("/admin/cash?sort=drop&dir=sideways")

    assert cash_stubs["list"]["sort"] == "date"
    assert cash_stubs["list"]["direction"] == "desc"


def test_operations_are_after_hostings(
    logged_client: TestClient,
    cash_stubs: dict[str, Any],
) -> None:
    page = logged_client.get("/admin/cash")

    assert page.text.index("Хостинги") < page.text.index('section-title">Операции')


def test_totals_average_per_month() -> None:
    """Среднее за месяц — сумма за всё время ÷ число месяцев с операциями."""

    class Db:
        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any]:
            return {"income": Decimal("6000"), "expense": Decimal("3000"), "months": 3}

    result = asyncio.run(cash.totals(Db()))  # type: ignore[arg-type]

    assert result["income"] == Decimal("6000")
    assert result["balance"] == Decimal("3000")
    assert result["income_avg"] == Decimal("2000.00")
    assert result["expense_avg"] == Decimal("1000.00")
    assert result["months"] == 3


def test_totals_without_operations() -> None:
    """Пустая касса: никаких делений на ноль."""

    class Db:
        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any]:
            return {"income": 0, "expense": 0, "months": 0}

    result = asyncio.run(cash.totals(Db()))  # type: ignore[arg-type]

    assert result["income_avg"] == Decimal("0.00")
    assert result["expense_avg"] == Decimal("0.00")
    assert result["balance"] == Decimal("0")
