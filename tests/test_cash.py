"""Касса: страница, валидация операций и оплата хостинга.

SQL кассы здесь подменяется заглушками: синтаксис запросов проверяет
tests/test_sql.py, а на сервере они уже работают с настоящей базой.
"""

from __future__ import annotations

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

    async def totals(db: Any) -> dict[str, Decimal]:
        return {
            "income": Decimal("5000"),
            "expense": Decimal("1000"),
            "balance": Decimal("4000"),
            "income_month": Decimal("2000"),
            "expense_month": Decimal("500"),
        }

    async def transactions(db: Any, limit: int = 100) -> list[dict[str, Any]]:
        return [
            {
                "id": 1,
                "kind": "income",
                "occurred_on": date(2026, 11, 30),
                "amount": Decimal("1500"),
                "category": "покупка подписки",
                "source": None,
                "note": None,
                "created_at": None,
            }
        ]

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

    async def pay_hosting(db: Any, hosting_id: int, admin_id: int) -> bool:
        captured["paid"] = hosting_id
        return True

    monkeypatch.setattr(cash, "totals", totals)
    monkeypatch.setattr(cash, "transactions", transactions)
    monkeypatch.setattr(cash, "hostings", hostings)
    monkeypatch.setattr(cash, "add_transaction", add_transaction)
    monkeypatch.setattr(cash, "pay_hosting", pay_hosting)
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
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=paid")
    assert cash_stubs["paid"] == 9
    assert fake_db.audit[-1]["action"] == "cash.hosting.pay"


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
