"""Быстрые тесты: конфиг, миграции, страницы и healthz — без сети и БД.

PostgreSQL подменяется заглушкой: тесты проверяют код приложения,
а не сервер базы. SQL проверяется на сервере при первом запуске.
"""

from __future__ import annotations

import ssl

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import MIGRATIONS_DIR, build_ssl
from app.main import create_app


class FakeDatabase:
    """Заглушка вместо PostgreSQL: приложение поднимается без БД."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def ping(self) -> bool:
        return self.healthy


def make_settings(**overrides: object) -> Settings:
    """Настройки без чтения .env: всё важное передаётся явно."""

    values: dict[str, object] = {
        "db_password": "test-password-123",
        "web_base_url": "http://testserver",
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def fake_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(settings: Settings, fake_db: FakeDatabase) -> TestClient:
    app = create_app(settings, database=fake_db)  # type: ignore[arg-type]
    with TestClient(app) as test_client:
        yield test_client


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
    versions = [
        int(path.name.split("_", 1)[0]) for path in MIGRATIONS_DIR.glob("*.sql")
    ]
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


def test_login_page_has_logo_and_button(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert "Личный кабинет" in response.text
    assert "/static/logo.svg" in response.text
    assert "Войти через Telegram" in response.text
    # До шага 2 кнопка выключена: вход ещё не подключён.
    assert "disabled" in response.text


def test_static_logo_is_served(client: TestClient) -> None:
    response = client.get("/static/logo.svg")
    assert response.status_code == 200
    assert "svg" in response.headers["content-type"]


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
    app = create_app(settings, database=FakeDatabase(healthy=False))  # type: ignore[arg-type]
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
