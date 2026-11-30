"""Лояльность: скидка за приглашённых, настройки и влияние на API бота."""

from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import ADMIN_TELEGRAM_ID, FakeDatabase

BOT_HEADERS = {"Authorization": "Bearer test-bot-token"}


def csrf(client: TestClient) -> str:
    client.get("/admin/discounts")
    return client.cookies.get("vpn_csrf") or ""


def discount(client: TestClient) -> dict:
    return client.get(
        f"/api/v1/discounts/by-telegram/{ADMIN_TELEGRAM_ID}",
        headers=BOT_HEADERS,
    ).json()


def test_page_shows_settings(logged_client: TestClient) -> None:
    page = logged_client.get("/admin/discounts")

    assert page.status_code == 200
    assert "Процент за одного приглашённого" in page.text
    assert "1 500 ₽" in page.text


def test_referrals_sum_discount(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=3)

    data = discount(logged_client)

    assert data["has_discount"] is True
    assert data["percent"] == 30
    assert data["source"] == "loyalty"
    assert "3" in data["reason"]


def test_add_referral_via_form(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = logged_client.post(
        "/admin/discounts/referrals",
        data={
            "csrf": csrf(logged_client),
            "referrer": str(ADMIN_TELEGRAM_ID),
            "invited": "555000111",
            "invited_name": "Пётр",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=added")
    assert fake_db.referrals[0]["invited_telegram_id"] == 555000111
    assert discount(logged_client)["percent"] == 10


def test_referral_requires_identity(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = logged_client.post(
        "/admin/discounts/referrals",
        data={
            "csrf": csrf(logged_client),
            "referrer": str(ADMIN_TELEGRAM_ID),
            "invited": "",
            "invited_name": "",
        },
    )

    assert response.status_code == 400
    assert "Укажите Telegram ID или имя" in response.text
    assert fake_db.referrals == []


def test_percent_changes_affect_discount(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)

    response = logged_client.post(
        "/admin/discounts/settings",
        data={"csrf": csrf(logged_client), "percent": "20", "base_price": "2000"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert fake_db.loyalty["percent_per_referral"] == 20
    assert discount(logged_client)["percent"] == 40


def test_percent_is_capped_at_100(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=12)

    assert discount(logged_client)["percent"] == 100


def test_manual_discount_wins_when_bigger(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=1)
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 50)

    data = discount(logged_client)

    assert data["percent"] == 50
    assert data["source"] == "manual"


def test_loyalty_wins_when_bigger(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=6)
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 20)

    data = discount(logged_client)

    assert data["percent"] == 60
    assert data["source"] == "loyalty"


def test_delete_referral_lowers_discount(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)
    referral_id = fake_db.referrals[0]["id"]

    response = logged_client.post(
        f"/admin/discounts/referrals/{referral_id}/delete",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert discount(logged_client)["percent"] == 10


def test_settings_validation(logged_client: TestClient) -> None:
    for percent in ("0", "101", "abc"):
        response = logged_client.post(
            "/admin/discounts/settings",
            data={
                "csrf": csrf(logged_client),
                "percent": percent,
                "base_price": "1500",
            },
        )
        assert response.status_code == 400
        assert "от 1 до 100" in response.text


def test_settings_require_csrf(logged_client: TestClient) -> None:
    response = logged_client.post(
        "/admin/discounts/settings",
        data={"percent": "15", "base_price": "1500"},
    )

    assert response.status_code == 403


def test_summary_has_use_button(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)

    page = logged_client.get("/admin/discounts")

    assert f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use" in page.text


def test_use_loyalty_keeps_history(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=3)

    response = logged_client.post(
        f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=loyalty_used")
    # история сохранилась: процент и число приглашённых зафиксированы
    assert fake_db.loyalty_usages[0]["percent"] == 30
    assert fake_db.loyalty_usages[0]["referrals"] == 3
    # скидка больше не действует
    assert discount(logged_client)["has_discount"] is False
    # видна в истории админки и в кабинете
    assert "лояльность" in logged_client.get("/admin/discounts").text
    assert "использована" in logged_client.get("/cabinet").text


def test_new_referrals_after_use_start_from_zero(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)
    logged_client.post(
        f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use",
        data={"csrf": csrf(logged_client)},
    )

    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=1)

    assert discount(logged_client)["percent"] == 10


def test_use_without_discount_reports_nothing(logged_client: TestClient) -> None:
    response = logged_client.post(
        f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=nothing")


def test_delete_used_discount(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)
    logged_client.post(
        f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use",
        data={"csrf": csrf(logged_client)},
    )
    usage_id = fake_db.loyalty_usages[0]["id"]

    response = logged_client.post(
        f"/admin/discounts/loyalty/usages/{usage_id}/delete",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=usage_deleted")
    assert fake_db.loyalty_usages == []
    assert "лояльность" not in logged_client.get("/admin/discounts").text
