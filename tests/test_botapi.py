"""API для бота: скидки, конфигурация и пульс (WEB_HANDOFF §4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.main import create_app
from conftest import ADMIN_TELEGRAM_ID, FakeDatabase, make_settings

BOT_HEADERS = {"Authorization": "Bearer test-bot-token"}


def discount_url(telegram_id: int = ADMIN_TELEGRAM_ID) -> str:
    return f"/api/v1/discounts/by-telegram/{telegram_id}"


def test_endpoints_require_bot_token(client: TestClient) -> None:
    assert client.get("/api/v1/bot/config").status_code == 401
    assert client.get(discount_url()).status_code == 401
    assert (
        client.post("/api/v1/bot/heartbeat", json={"version": "1.0"}).status_code == 401
    )


def test_api_disabled_without_token(fake_db: FakeDatabase) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(web_api_token=""),
        database=fake_db,
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/bot/config")

    assert response.status_code == 503


def test_no_discount_returns_200(client: TestClient) -> None:
    response = client.get(discount_url(), headers=BOT_HEADERS)

    assert response.status_code == 200
    assert response.json() == {
        "telegram_id": ADMIN_TELEGRAM_ID,
        "has_discount": False,
        "percent": 0,
    }


def test_discount_shape(client: TestClient, fake_db: FakeDatabase) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 15, reason="Лояльность")

    data = client.get(discount_url(), headers=BOT_HEADERS).json()

    assert data["has_discount"] is True
    assert data["percent"] == 15
    assert data["reason"] == "Лояльность"
    assert data["source"] == "manual"
    assert data["expires_at"] is None


def test_discount_expiry_is_iso_utc(client: TestClient, fake_db: FakeDatabase) -> None:
    expires = datetime(2026, 12, 31, 20, 59, 59, tzinfo=UTC)
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 10, expires_at=expires)

    data = client.get(discount_url(), headers=BOT_HEADERS).json()

    assert data["expires_at"] == "2026-12-31T20:59:59Z"


def test_used_and_expired_discounts_are_ignored(
    client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 50, used=True)
    fake_db.add_discount(
        ADMIN_TELEGRAM_ID,
        40,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )

    data = client.get(discount_url(), headers=BOT_HEADERS).json()

    assert data["has_discount"] is False


def test_highest_percent_wins(client: TestClient, fake_db: FakeDatabase) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 10)
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 25)
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 15)

    data = client.get(discount_url(), headers=BOT_HEADERS).json()

    assert data["percent"] == 25


def test_config_defaults(client: TestClient) -> None:
    data = client.get("/api/v1/bot/config", headers=BOT_HEADERS).json()

    assert data["flags"] == {"reissue": True, "device_monitor": True}
    assert data["maintenance"] is False
    assert data["updated_at"] is None


def test_heartbeat_is_saved(client: TestClient, fake_db: FakeDatabase) -> None:
    response = client.post(
        "/api/v1/bot/heartbeat",
        headers=BOT_HEADERS,
        json={
            "version": "1.2.0",
            "subscriptions": 70,
            "active": 59,
            "outbox_failed": 234,
            "nodes_online": 9,
            "uptime_seconds": 12345,
        },
    )

    assert response.status_code == 204
    payload = fake_db.heartbeats[-1]["payload"]
    assert payload["version"] == "1.2.0"
    assert payload["subscriptions"] == 70
    assert payload["nodes_online"] == 9


def test_heartbeat_rejects_negative_counters(client: TestClient) -> None:
    response = client.post(
        "/api/v1/bot/heartbeat",
        headers=BOT_HEADERS,
        json={"version": "1.0", "subscriptions": -1},
    )

    assert response.status_code == 422
