"""Общие фикстуры тестов: настройки, заглушка БД и HTTP-клиент.

PostgreSQL не поднимается: приложение работает с FakeDatabase,
поэтому тесты быстрые и не требуют docker.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.auth import start_limiter
from app.config import Settings
from app.main import create_app


class FakeDatabase:
    """Заглушка Database: те же методы, но словари в памяти."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.started = False
        self.closed = False
        self.login_sessions: dict[str, dict[str, object]] = {}
        self.cabinet_sessions: dict[str, dict[str, object]] = {}
        self.users: dict[int, dict[str, object]] = {}

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def ping(self) -> bool:
        return self.healthy

    # --- Вход ---

    async def create_login_session(
        self,
        token_hash: str,
        browser_id: str,
        ttl_seconds: int,
    ) -> None:
        self.login_sessions[token_hash] = {
            "browser_id": browser_id,
            "telegram_id": None,
            "status": "pending",
            "expires_at": datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        }

    async def login_session(self, token_hash: str) -> dict[str, object] | None:
        row = self.login_sessions.get(token_hash)
        if row is None:
            return None
        return {**row, "expired": row["expires_at"] <= datetime.now(UTC)}  # type: ignore[operator]

    async def expire_login_session(self, token_hash: str) -> None:
        row = self.login_sessions.get(token_hash)
        if row is not None:
            row["status"] = "expired"

    async def confirm_login_session(self, token_hash: str, telegram_id: int) -> bool:
        row = self.login_sessions.get(token_hash)
        if row is None or row["status"] != "pending":
            return False
        if row["expires_at"] <= datetime.now(UTC):  # type: ignore[operator]
            return False
        row["status"] = "confirmed"
        row["telegram_id"] = telegram_id
        return True

    async def take_login_session(self, token_hash: str) -> int | None:
        row = self.login_sessions.get(token_hash)
        if row is None or row["status"] != "confirmed":
            return None
        self.login_sessions.pop(token_hash)
        return int(row["telegram_id"])  # type: ignore[arg-type]

    async def upsert_user(self, telegram_id: int, username: str | None) -> None:
        now = datetime.now(UTC)
        user = self.users.setdefault(
            telegram_id,
            {
                "telegram_id": telegram_id,
                "username": username,
                "first_seen_at": now,
                "last_seen_at": now,
            },
        )
        if username:
            user["username"] = username
        user["last_seen_at"] = now

    async def touch_user(self, telegram_id: int) -> None:
        user = self.users.get(telegram_id)
        if user is not None:
            user["last_seen_at"] = datetime.now(UTC)

    # --- Сессии кабинета ---

    async def create_cabinet_session(
        self,
        token_hash: str,
        telegram_id: int,
        ttl_seconds: int,
    ) -> None:
        now = datetime.now(UTC)
        self.cabinet_sessions[token_hash] = {
            "telegram_id": telegram_id,
            "created_at": now,
            "expires_at": now + timedelta(seconds=ttl_seconds),
        }

    async def cabinet_session_user(self, token_hash: str) -> dict[str, object] | None:
        session = self.cabinet_sessions.get(token_hash)
        if session is None or session["expires_at"] <= datetime.now(UTC):  # type: ignore[operator]
            return None
        user = self.users.get(int(session["telegram_id"]))  # type: ignore[arg-type]
        if user is None:
            return None
        return {
            "telegram_id": user["telegram_id"],
            "username": user["username"],
            "first_seen_at": user["first_seen_at"],
            "last_seen_at": user["last_seen_at"],
            "created_at": session["created_at"],
            "expires_at": session["expires_at"],
        }

    async def delete_cabinet_session(self, token_hash: str) -> None:
        self.cabinet_sessions.pop(token_hash, None)


def make_settings(**overrides: object) -> Settings:
    """Настройки без чтения .env: всё важное передаётся явно."""

    values: dict[str, object] = {
        "db_password": "test-password-123",
        "web_base_url": "http://testserver",
        "bot_username": "test_bot",
        "web_api_token": "test-bot-token",
        # В тестах http://testserver, поэтому Secure-cookie не отправилась бы.
        "cookie_secure": False,
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> None:
    """Счётчик попыток входа — общий на процесс, между тестами его сбрасываем."""

    start_limiter.reset()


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
