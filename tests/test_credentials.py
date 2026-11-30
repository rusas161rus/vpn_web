"""Вход по логину и паролю: хеши, установка и вход без Telegram."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import credentials
from conftest import ADMIN_TELEGRAM_ID, FakeDatabase


def csrf(client: TestClient) -> str:
    client.get("/login")
    return client.cookies.get("vpn_csrf") or ""


def set_credentials(
    client: TestClient,
    *,
    login: str = "ivan",
    password: str = "secret-pass",
    repeat: str | None = None,
) -> object:
    return client.post(
        "/cabinet/credentials",
        data={
            "csrf": client.cookies.get("vpn_csrf") or "",
            "login": login,
            "password": password,
            "password_repeat": password if repeat is None else repeat,
        },
        follow_redirects=False,
    )


# --- Хеширование и проверки ---


def test_hash_roundtrip() -> None:
    digest, salt = credentials.hash_password("secret-pass")

    assert digest != "secret-pass"
    assert credentials.verify_password("secret-pass", salt, digest)
    assert not credentials.verify_password("other-pass", salt, digest)


def test_hash_is_deterministic_with_salt() -> None:
    first, salt = credentials.hash_password("secret-pass")

    assert credentials.hash_password("secret-pass", salt)[0] == first


def test_login_format() -> None:
    assert credentials.login_error("ivan") is None
    assert credentials.login_error("iv") is not None
    assert credentials.login_error("Иван") is not None
    assert credentials.login_error("bad login") is not None


def test_password_length() -> None:
    assert credentials.password_error("12345678") is None
    assert credentials.password_error("short") is not None


def test_login_normalizes_case() -> None:
    assert credentials.normalize_login("  Ivan ") == "ivan"


# --- Страница входа ---


def test_login_page_has_password_form(client: TestClient) -> None:
    page = client.get("/login")

    assert 'name="login"' in page.text
    assert 'name="password"' in page.text
    assert "Войти по паролю" in page.text


# --- Установка логина и пароля ---


def test_set_credentials(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = set_credentials(logged_client)

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=credentials")
    assert fake_db.credentials[ADMIN_TELEGRAM_ID]["login"] == "ivan"
    assert "Логин: <code>ivan</code>" in logged_client.get("/cabinet").text


def test_weak_password_is_rejected(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = set_credentials(logged_client, password="short")

    assert response.headers["location"].endswith("err=password")
    assert fake_db.credentials == {}


def test_password_mismatch_is_rejected(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = set_credentials(logged_client, repeat="other-pass")

    assert response.headers["location"].endswith("err=mismatch")
    assert fake_db.credentials == {}


def test_bad_login_is_rejected(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = set_credentials(logged_client, login="иван")

    assert response.headers["location"].endswith("err=login")
    assert fake_db.credentials == {}


def test_taken_login_is_rejected(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.credentials[555000111] = {
        "telegram_id": 555000111,
        "login": "ivan",
        "password_hash": "hash",
        "password_salt": "salt",
        "updated_at": None,
    }

    response = set_credentials(logged_client, login="Ivan")

    assert response.headers["location"].endswith("err=taken")
    assert ADMIN_TELEGRAM_ID not in fake_db.credentials


def test_delete_credentials(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    set_credentials(logged_client)

    response = logged_client.post(
        "/cabinet/credentials/delete",
        data={"csrf": logged_client.cookies.get("vpn_csrf") or ""},
        follow_redirects=False,
    )

    assert response.headers["location"].endswith("ok=credentials_deleted")
    assert fake_db.credentials == {}


# --- Вход по паролю ---


def test_password_login(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    set_credentials(logged_client)
    logged_client.post("/logout")

    response = logged_client.post(
        "/login",
        data={"csrf": csrf(logged_client), "login": "Ivan", "password": "secret-pass"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/cabinet"
    assert logged_client.get("/cabinet").status_code == 200


def test_password_login_rejects_wrong_password(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    set_credentials(logged_client)
    logged_client.post("/logout")

    response = logged_client.post(
        "/login",
        data={"csrf": csrf(logged_client), "login": "ivan", "password": "wrong-pass"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?err=bad"
    assert logged_client.cookies.get("vpn_session") is None


def test_password_login_requires_csrf(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    set_credentials(logged_client)
    logged_client.post("/logout")

    response = logged_client.post(
        "/login",
        data={"login": "ivan", "password": "secret-pass"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login?err=csrf"


def test_password_login_is_rate_limited(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    set_credentials(logged_client)
    logged_client.post("/logout")
    token = csrf(logged_client)

    last = None
    for _ in range(12):
        last = logged_client.post(
            "/login",
            data={"csrf": token, "login": "ivan", "password": "wrong-pass"},
            follow_redirects=False,
        )

    assert last is not None
    assert last.headers["location"] == "/login?err=limit"


def test_cabinet_without_credentials_shows_hint(logged_client: TestClient) -> None:
    page = logged_client.get("/cabinet")

    assert "Задайте логин и пароль" in page.text
