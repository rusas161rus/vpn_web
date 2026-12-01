"""Telegram Mini App: проверка initData и вход без deep link."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app import miniapp
from conftest import ADMIN_TELEGRAM_ID, FakeDatabase

BOT_TOKEN = "123456:test-bot-token"


def signed_init_data(
    telegram_id: int = ADMIN_TELEGRAM_ID,
    *,
    username: str = "admin_user",
    auth_date: int | None = None,
    bot_token: str = BOT_TOKEN,
) -> str:
    """Собрать initData с правильной подписью, как это делает Telegram."""

    values = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAH-test",
        "user": json.dumps(
            {"id": telegram_id, "username": username, "first_name": "Admin"},
            separators=(",", ":"),
        ),
    }
    check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    values["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(values)


def test_verify_accepts_valid_signature() -> None:
    data = miniapp.verify(signed_init_data(), BOT_TOKEN)

    assert data is not None
    assert data["user"]["id"] == ADMIN_TELEGRAM_ID


def test_verify_rejects_broken_signature() -> None:
    init_data = signed_init_data() + "x"

    assert miniapp.verify(init_data, BOT_TOKEN) is None


def test_verify_rejects_other_bot_token() -> None:
    init_data = signed_init_data(bot_token="999:other")

    assert miniapp.verify(init_data, BOT_TOKEN) is None


def test_verify_rejects_stale_auth_date() -> None:
    init_data = signed_init_data(auth_date=int(time.time()) - 7200)

    assert miniapp.verify(init_data, BOT_TOKEN) is None


def test_verify_without_token_is_disabled() -> None:
    assert miniapp.verify(signed_init_data(), "") is None


def test_miniapp_page_opens(client: TestClient) -> None:
    page = client.get("/app")

    assert page.status_code == 200
    assert "telegram-web-app.js" in page.text
    # Окно согласия внутри Mini App не нужно: оно перекрыло бы вход.
    assert "consent-overlay" not in page.text


def test_miniapp_page_has_consent_boxes(client: TestClient) -> None:
    page = client.get("/app")

    assert page.text.count('type="checkbox"') == 2
    assert 'href="/cookies"' in page.text
    assert 'href="/terms"' in page.text
    # Кнопка выключена, пока не отмечены оба пункта.
    assert "Отметьте оба пункта" in page.text
    assert "disabled" in page.text


def test_miniapp_csp_allows_telegram(client: TestClient) -> None:
    headers = client.get("/app").headers

    assert "https://telegram.org" in headers["content-security-policy"]
    assert "frame-ancestors" in headers["content-security-policy"]
    assert "x-frame-options" not in headers


def test_miniapp_login_creates_session(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/miniapp",
        json={"init_data": signed_init_data(), "consent": True},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert client.cookies.get("vpn_session")
    assert client.get("/cabinet", follow_redirects=False).status_code == 200


def test_miniapp_requires_consent_first(
    client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    """Без согласия сессия не выдаётся — сначала документы."""

    response = client.post(
        "/api/v1/auth/miniapp",
        json={"init_data": signed_init_data()},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "consent_required"
    assert "vpn_session" not in client.cookies
    assert fake_db.consents == {}

    accepted = client.post(
        "/api/v1/auth/miniapp",
        json={"init_data": signed_init_data(), "consent": True},
    )

    assert accepted.status_code == 200
    assert fake_db.consents[ADMIN_TELEGRAM_ID] == "1"

    # Сохранённое согласие: повторный вход уже без окна.
    again = client.post(
        "/api/v1/auth/miniapp",
        json={"init_data": signed_init_data()},
    )

    assert again.status_code == 200


def test_miniapp_login_rejects_forged_data(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/miniapp",
        json={"init_data": signed_init_data(bot_token="999:other")},
    )

    assert response.status_code == 401
    assert "vpn_session" not in client.cookies


def test_miniapp_login_without_bot_token(client: TestClient, fake_db: object) -> None:
    """BOT_TOKEN не заполнен — честная ошибка вместо тихого отказа."""

    from app.main import create_app
    from conftest import make_settings

    app = create_app(make_settings(bot_token=""), database=fake_db)  # type: ignore[arg-type]
    with TestClient(app) as local:
        response = local.post(
            "/api/v1/auth/miniapp",
            json={"init_data": signed_init_data()},
        )

    assert response.status_code == 503
