"""Быстрые тесты каркаса: конфиг, миграции, страницы и healthz — без БД."""

from __future__ import annotations

import ssl

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import MIGRATIONS_DIR, build_ssl
from app.main import create_app
from conftest import FakeDatabase, make_settings

# --- Конфигурация ---


def test_admin_ids_are_parsed() -> None:
    settings = make_settings(admin_telegram_ids="111, 222 ,")
    assert settings.admin_ids == {111, 222}
    assert settings.is_admin(222)
    assert not settings.is_admin(None)


def test_database_dsn_escapes_password() -> None:
    settings = make_settings(db_password="p@ss:w/rd#1", db_user="u", db_name="d")
    dsn = settings.database_dsn
    assert dsn == "postgresql://u:p%40ss%3Aw%2Frd%231@127.0.0.1:5432/d"


def test_public_summary_hides_secrets() -> None:
    settings = make_settings(
        web_api_token="super-secret-token",
        remnawave_api_token="remnawave-secret",
    )
    summary = str(settings.public_summary())
    assert "super-secret-token" not in summary
    assert "remnawave-secret" not in summary
    assert "test-password-123" not in summary


# --- Миграции ---


def test_migrations_are_numbered_uniquely() -> None:
    # glob не гарантирует порядок (на Linux файлы идут как получится),
    # поэтому сначала сортируем по имени — так же, как это делает приложение.
    paths = sorted(MIGRATIONS_DIR.glob("*.sql"))
    versions = [int(path.name.split("_", 1)[0]) for path in paths]

    assert versions, "в app/migrations нет ни одного .sql"
    assert len(versions) == len(set(versions)), "номера миграций дублируются"
    assert versions == sorted(versions), "миграции должны идти по возрастанию"


def test_migrations_are_not_empty() -> None:
    for path in MIGRATIONS_DIR.glob("*.sql"):
        assert path.read_text(encoding="utf-8").strip(), f"пустая миграция {path.name}"


# --- Подключение к БД ---


def test_build_ssl_disables_tls() -> None:
    assert build_ssl("disable") is False


def test_build_ssl_require_returns_context() -> None:
    context = build_ssl("require")
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is False


def test_build_ssl_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="DB_SSLMODE"):
        build_ssl("sometimes")


# --- Страницы ---


def test_index_redirects_to_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_page_has_active_button(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert "Личный кабинет" in response.text
    assert "/static/logo.png" in response.text
    assert "/static/logo-hero.jpg" in response.text
    assert "Войти через Telegram" in response.text
    # Кнопка активна: шаг 2 подключил вход.
    assert "data-login-button" in response.text
    assert "disabled" not in response.text
    assert "/static/login.js" in response.text


def test_static_logo_is_served(client: TestClient) -> None:
    response = client.get("/static/logo.png")
    assert response.status_code == 200
    assert "png" in response.headers["content-type"]


def test_login_script_is_served(client: TestClient) -> None:
    response = client.get("/static/login.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_docs_are_disabled_by_default(client: TestClient) -> None:
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_security_headers_are_set(client: TestClient) -> None:
    response = client.get("/login")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]


# --- Живость и жизненный цикл ---


def test_healthz_reports_ok(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_healthz_reports_down(settings: Settings) -> None:
    app = create_app(  # type: ignore[arg-type]
        settings,
        database=FakeDatabase(healthy=False),
    )
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "down"}


def test_lifespan_starts_and_stops_database(
    settings: Settings,
    fake_db: FakeDatabase,
) -> None:
    app = create_app(settings, database=fake_db)  # type: ignore[arg-type]
    with TestClient(app):
        assert fake_db.started
    assert fake_db.closed


def test_static_assets_are_versioned(client: TestClient) -> None:
    """Версия в ссылке: иначе браузер и NPM держат старый CSS."""

    page = client.get("/login")

    assert "app.css?v=" in page.text


def test_pages_and_static_are_revalidated(client: TestClient) -> None:
    page = client.get("/login")
    asset = client.get("/static/app.css")

    # Страницы не кэшируются совсем: в них данные пользователя.
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["vary"] == "Cookie"
    # Версионированная статика — с проверкой на сервере.
    assert asset.headers["cache-control"] == "no-cache"


def test_version_is_served(client: TestClient) -> None:
    """По /version видно, какой коммит запущен в контейнере."""

    response = client.get("/version")

    assert response.status_code == 200
    assert "revision" in response.json()
    assert response.headers["cache-control"] == "no-store"
