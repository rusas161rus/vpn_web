"""Полный сценарий входа: deep link → подтверждение ботом → кабинет."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from conftest import FakeDatabase, make_settings

BOT_HEADERS = {"Authorization": "Bearer test-bot-token"}


def start_login(client: TestClient) -> dict[str, Any]:
    """Начать вход и вернуть ответ /auth/telegram/start."""

    response = client.post("/api/v1/auth/telegram/start")
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client: TestClient, token: str, telegram_id: int = 123456789) -> Any:
    """Имитировать вызов confirm от бота."""

    return client.post(
        "/api/v1/auth/telegram/confirm",
        headers=BOT_HEADERS,
        json={
            "token": token,
            "telegram_id": telegram_id,
            "username": "budnikov_ra",
        },
    )


def test_start_returns_deep_link(client: TestClient) -> None:
    data = start_login(client)

    assert len(data["token"]) == 32
    assert data["deep_link"] == (f"https://t.me/test_bot?start=web_{data['token']}")
    assert data["expires_at"].endswith("Z")
    assert client.cookies.get("vpn_browser")


def test_start_disabled_without_bot_username(
    settings: Settings,
    fake_db: FakeDatabase,
) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(bot_username=""),
        database=fake_db,
    )
    with TestClient(app) as client:
        response = client.post("/api/v1/auth/telegram/start")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "login_disabled"


def test_start_is_rate_limited(
    settings: Settings,
    fake_db: FakeDatabase,
) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(login_rate_limit_per_minute=2),
        database=fake_db,
    )
    with TestClient(app) as client:
        assert client.post("/api/v1/auth/telegram/start").status_code == 200
        assert client.post("/api/v1/auth/telegram/start").status_code == 200
        response = client.post("/api/v1/auth/telegram/start")

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_requests"


def test_status_requires_same_browser(client: TestClient) -> None:
    token = start_login(client)["token"]

    # Другой браузер: нет cookie vpn_browser.
    client.cookies.clear()
    response = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": token},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "browser_mismatch"


def test_unknown_token_returns_404(client: TestClient) -> None:
    response = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": "0" * 32},
    )

    assert response.status_code == 404


def test_confirm_requires_bot_token(client: TestClient) -> None:
    token = start_login(client)["token"]
    payload = {"token": token, "telegram_id": 1, "username": "x"}

    assert client.post("/api/v1/auth/telegram/confirm", json=payload).status_code == 401
    bad = {"Authorization": "Bearer wrong"}
    assert (
        client.post(
            "/api/v1/auth/telegram/confirm",
            headers=bad,
            json=payload,
        ).status_code
        == 401
    )


def test_confirm_disabled_without_api_token(
    settings: Settings,
    fake_db: FakeDatabase,
) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(web_api_token=""),
        database=fake_db,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/telegram/confirm",
            headers=BOT_HEADERS,
            json={"token": "0" * 32, "telegram_id": 1},
        )

    assert response.status_code == 503


def test_full_login_flow(client: TestClient) -> None:
    token = start_login(client)["token"]

    pending = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": token},
    )
    assert pending.status_code == 200
    assert pending.json() == {"status": "pending"}

    assert confirm(client, token).status_code == 204

    confirmed = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": token},
    )
    assert confirmed.status_code == 200
    assert confirmed.json() == {
        "status": "confirmed",
        "telegram_id": 123456789,
    }
    assert client.cookies.get("vpn_session")

    cabinet = client.get("/cabinet")
    assert cabinet.status_code == 200
    assert "@budnikov_ra" in cabinet.text
    assert "123456789" in cabinet.text


def test_token_is_single_use(client: TestClient) -> None:
    token = start_login(client)["token"]
    confirm(client, token)

    first = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": token},
    )
    assert first.status_code == 200

    second = client.get(
        "/api/v1/auth/telegram/status",
        params={"token": token},
    )
    assert second.status_code == 404


def test_confirm_twice_returns_conflict(client: TestClient) -> None:
    token = start_login(client)["token"]
    assert confirm(client, token).status_code == 204
    assert confirm(client, token).status_code == 409


def test_expired_login_token(
    fake_db: FakeDatabase,
) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(login_token_ttl_minutes=0),
        database=fake_db,
    )
    with TestClient(app) as client:
        token = client.post("/api/v1/auth/telegram/start").json()["token"]

        assert confirm(client, token).status_code == 410

        status = client.get(
            "/api/v1/auth/telegram/status",
            params={"token": token},
        )
        assert status.json() == {"status": "expired"}


def test_login_page_redirects_authenticated_user(client: TestClient) -> None:
    token = start_login(client)["token"]
    confirm(client, token)
    client.get("/api/v1/auth/telegram/status", params={"token": token})

    response = client.get("/login", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/cabinet"


def test_logout_clears_session(client: TestClient) -> None:
    token = start_login(client)["token"]
    confirm(client, token)
    client.get("/api/v1/auth/telegram/status", params={"token": token})
    assert client.get("/cabinet").status_code == 200

    response = client.post("/logout", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.get("/cabinet", follow_redirects=False).status_code == 303


def test_cabinet_requires_login(client: TestClient) -> None:
    response = client.get("/cabinet", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_page_without_bot_username_shows_setup_hint(
    settings: Settings,
    fake_db: FakeDatabase,
) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(bot_username=""),
        database=fake_db,
    )
    with TestClient(app) as client:
        page = client.get("/login")

    assert page.status_code == 200
    assert "BOT_USERNAME" in page.text
    assert "data-login-button" not in page.text


def test_auth_responses_are_not_cached(client: TestClient) -> None:
    response = client.post("/api/v1/auth/telegram/start")

    assert response.headers["cache-control"] == "no-store"


def test_session_is_bound_to_browser_cookies(fake_db: FakeDatabase) -> None:
    """Второй «браузер» без cookie сессии видит только форму входа."""

    from fastapi.testclient import TestClient

    from app.main import create_app
    from conftest import login, make_settings

    app = create_app(make_settings(), database=fake_db)  # type: ignore[arg-type]

    with TestClient(app) as first:
        login(first)
        assert first.get("/cabinet", follow_redirects=False).status_code == 200

        with TestClient(app) as other:
            response = other.get("/cabinet", follow_redirects=False)

            assert response.status_code == 303
            assert response.headers["location"] == "/login"
