"""Общие фикстуры тестов: настройки, заглушка БД и HTTP-клиент.

PostgreSQL не поднимается: приложение работает с FakeDatabase. Заглушка
понимает только те SQL-запросы, которые есть в коде: неизвестный запрос
роняет тест, а не возвращает пустой ответ — иначе ошибки в SQL проходили
бы мимо тестов (уже научены горьким опытом с `user.telegram_id`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import start_limiter
from app.botconfig import DEFAULT_FLAGS
from app.config import Settings
from app.main import create_app
from app.web import password_limiter

ADMIN_TELEGRAM_ID = 123456789


class FakeDatabase:
    """Заглушка Database: те же методы, но данные в памяти."""

    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.started = False
        self.closed = False

        # Вход и сессии
        self.login_sessions: dict[str, dict[str, Any]] = {}
        self.cabinet_sessions: dict[str, dict[str, Any]] = {}
        self.users: dict[int, dict[str, Any]] = {}
        self.consents: dict[int, str] = {}

        # Скидки, конфигурация бота, аудит
        self.discounts: list[dict[str, Any]] = []
        self.next_discount_id = 1
        self.bot_config: dict[str, Any] = {
            "flags": dict(DEFAULT_FLAGS),
            "maintenance": False,
            "updated_at": None,
        }
        self.heartbeats: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.next_audit_id = 1

        # Лояльность: приглашённые и параметры программы
        self.loyalty: dict[str, Any] = {
            "percent_per_referral": 10,
            "base_price": Decimal("1500.00"),
            "updated_at": None,
        }
        self.referrals: list[dict[str, Any]] = []
        self.next_referral_id = 1
        self.loyalty_usages: list[dict[str, Any]] = []
        self.next_usage_id = 1

        # Трафик по дням: состояние счётчика и дневные приросты
        self.traffic_state: dict[int, int] = {}
        self.traffic_daily: list[dict[str, Any]] = []

        # Вход по логину и паролю
        self.credentials: dict[int, dict[str, Any]] = {}

        # Информационное сообщение админа для кабинета
        self.announcement: dict[str, Any] | None = None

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

    async def login_session(self, token_hash: str) -> dict[str, Any] | None:
        row = self.login_sessions.get(token_hash)
        if row is None:
            return None
        return {**row, "expired": row["expires_at"] <= datetime.now(UTC)}

    async def expire_login_session(self, token_hash: str) -> None:
        row = self.login_sessions.get(token_hash)
        if row is not None:
            row["status"] = "expired"

    async def confirm_login_session(self, token_hash: str, telegram_id: int) -> bool:
        row = self.login_sessions.get(token_hash)
        if row is None or row["status"] != "pending":
            return False
        if row["expires_at"] <= datetime.now(UTC):
            return False
        row["status"] = "confirmed"
        row["telegram_id"] = telegram_id
        return True

    async def take_login_session(self, token_hash: str) -> int | None:
        row = self.login_sessions.get(token_hash)
        if row is None or row["status"] != "confirmed":
            return None
        self.login_sessions.pop(token_hash)
        return int(row["telegram_id"])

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

    async def consent_given(self, telegram_id: int, version: str) -> bool:
        return self.consents.get(int(telegram_id)) == version

    async def save_consent(self, telegram_id: int, version: str) -> None:
        self.consents[int(telegram_id)] = version

    async def touch_user(self, telegram_id: int) -> None:
        user = self.users.get(telegram_id)
        if user is not None:
            user["last_seen_at"] = datetime.now(UTC)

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
            "last_used_at": now,
        }

    async def cabinet_session_user(self, token_hash: str) -> dict[str, Any] | None:
        session = self.cabinet_sessions.get(token_hash)
        if session is None or session["expires_at"] <= datetime.now(UTC):
            return None
        session["last_used_at"] = datetime.now(UTC)
        user = self.users.get(int(session["telegram_id"]))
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

    # --- Низкоуровневые методы: мини-заглушка SQL ---
    #
    # Домен-модули (скидки, конфигурация бота, аудит) обращаются к базе
    # напрямую. Заглушка распознаёт запросы по фрагментам SQL.

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        sql = _flat(query)

        if "AS users," in sql:
            return self._stats()
        if "FROM web_consents" in sql:
            return {"exists": 1} if self.consents.get(int(args[0])) == args[1] else None
        if "FROM announcement" in sql:
            return self.announcement
        if "INSERT INTO announcement" in sql:
            self.announcement = {
                "body": args[0],
                "updated_at": datetime.now(UTC),
            }
            return dict(self.announcement)
        if "FROM web_credentials" in sql and "WHERE login" in sql:
            return next(
                (row for row in self.credentials.values() if row["login"] == args[0]),
                None,
            )
        if "FROM web_credentials" in sql:
            row = self.credentials.get(int(args[0]))
            if row is None:
                return None
            return {"login": row["login"], "updated_at": row["updated_at"]}
        if "FROM bot_config" in sql:
            return self.bot_config
        if "FROM loyalty_settings" in sql:
            return self.loyalty
        if "INSERT INTO referrals" in sql:
            return self._add_referral(*args)
        if "INSERT INTO loyalty_usages" in sql:
            return self._add_usage(*args)
        if "INSERT INTO discounts" in sql:
            return self._create_discount(*args)
        if "FROM discounts" in sql and "ORDER BY percent DESC" in sql:
            return _active(self.discounts, int(args[0]))
        if "FROM bot_heartbeat" in sql:
            return self.heartbeats[-1] if self.heartbeats else None

        raise AssertionError(f"FakeDatabase.fetchrow: неизвестный SQL: {sql[:100]}")

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        sql = _flat(query)

        if "FROM loyalty_usages" in sql:
            return self._usage_list(args[1], int(args[0]))
        if "FROM referrals" in sql and "referrer_telegram_id = $1" in sql:
            return self._referrals_for(int(args[0]), int(args[1]))
        if "FROM referrals" in sql and "GROUP BY" in sql:
            return self._referral_summary(int(args[0]))
        if "FROM referrals" in sql:
            include_redeemed = bool(args[1]) if len(args) > 1 else False
            rows = [
                row
                for row in self.referrals
                if include_redeemed or not row["redeemed_at"]
            ]
            return list(reversed(rows))[: int(args[0])]
        if "FROM traffic_daily" in sql:
            return self._traffic_points(set(args[0]), args[1])
        if "FROM traffic_state" in sql:
            return [
                {"remnawave_user_id": user_id, "last_used_bytes": used}
                for user_id, used in self.traffic_state.items()
            ]
        if "FROM discounts" in sql and "telegram_id = $2" in sql:
            return _discount_page(
                self.discounts, limit=int(args[0]), telegram_id=args[1]
            )
        if "FROM discounts" in sql and "ORDER BY created_at DESC" in sql:
            return _discount_page(
                self.discounts,
                limit=int(args[1]),
                telegram_id=int(args[0]),
                by_created=True,
            )
        if "FROM admin_audit" in sql:
            return list(reversed(self.audit))[: int(args[0])]

        raise AssertionError(f"FakeDatabase.fetch: неизвестный SQL: {sql[:100]}")

    async def fetchval(self, query: str, *args: Any) -> Any:
        sql = _flat(query)

        if "DELETE FROM announcement" in sql:
            removed = self.announcement is not None
            self.announcement = None
            return True if removed else None
        if "DELETE FROM loyalty_usages" in sql:
            target = int(args[0])
            for index, row in enumerate(self.loyalty_usages):
                if row["id"] == target:
                    self.loyalty_usages.pop(index)
                    return True
            return None
        if "DELETE FROM web_credentials" in sql:
            removed = self.credentials.pop(int(args[0]), None)
            return True if removed is not None else None
        if "count(*) FROM referrals" in sql:
            return self._referral_count(int(args[0]))
        if "DELETE FROM referrals" in sql:
            return _delete(self.referrals, int(args[0]))
        if "UPDATE discounts" in sql:
            return _mark_used(self.discounts, int(args[0]))
        if "DELETE FROM discounts" in sql:
            return _delete(self.discounts, int(args[0]))

        raise AssertionError(f"FakeDatabase.fetchval: неизвестный SQL: {sql[:100]}")

    async def execute(self, query: str, *args: Any) -> str:
        sql = _flat(query)

        if "INSERT INTO web_consents" in sql:
            self.consents[int(args[0])] = args[1]
            return "INSERT 0 1"
        if "INSERT INTO admin_audit" in sql:
            self.audit.append(
                {
                    "id": self.next_audit_id,
                    "admin_telegram_id": args[0],
                    "action": args[1],
                    "payload": args[2] if isinstance(args[2], dict) else {},
                    "created_at": datetime.now(UTC),
                }
            )
            self.next_audit_id += 1
            return "INSERT 0 1"

        if "INSERT INTO bot_heartbeat" in sql:
            self.heartbeats.append(
                {"payload": args[0], "received_at": datetime.now(UTC)}
            )
            return "INSERT 0 1"

        if "DELETE FROM bot_heartbeat" in sql:
            return "DELETE 0"

        if "UPDATE bot_config" in sql:
            self.bot_config = {
                "flags": {**DEFAULT_FLAGS, **args[0]},
                "maintenance": bool(args[1]),
                "updated_at": datetime.now(UTC),
            }
            return "UPDATE 1"

        if "INSERT INTO traffic_state" in sql or "UPDATE traffic_state" in sql:
            self.traffic_state[int(args[0])] = int(args[1])
            return "INSERT 0 1"

        if "INSERT INTO traffic_daily" in sql:
            user_id, day, delta = int(args[0]), args[1], int(args[2])
            for row in self.traffic_daily:
                if row["remnawave_user_id"] == user_id and row["day"] == day:
                    row["bytes"] += delta
                    return "UPDATE 1"
            self.traffic_daily.append(
                {"remnawave_user_id": user_id, "day": day, "bytes": delta}
            )
            return "INSERT 0 1"

        if "UPDATE referrals" in sql:
            for row in self.referrals:
                if (
                    row["referrer_telegram_id"] == int(args[0])
                    and not row["redeemed_at"]
                ):
                    row["redeemed_at"] = datetime.now(UTC)
                    if len(args) > 2:
                        row["usage_id"] = args[2]
            return "UPDATE 1"

        if "INSERT INTO web_credentials" in sql:
            telegram_id = int(args[0])
            self.credentials[telegram_id] = {
                "telegram_id": telegram_id,
                "login": args[1],
                "password_hash": args[2],
                "password_salt": args[3],
                "updated_at": datetime.now(UTC),
            }
            return "INSERT 0 1"

        if "UPDATE loyalty_settings" in sql:
            self.loyalty = {
                "percent_per_referral": int(args[0]),
                "base_price": Decimal(str(args[1])),
                "updated_at": datetime.now(UTC),
            }
            return "UPDATE 1"

        raise AssertionError(f"FakeDatabase.execute: неизвестный SQL: {sql[:100]}")

    # --- Внутренние помощники заглушки ---

    def _stats(self) -> dict[str, int]:
        now = datetime.now(UTC)
        active_ids = {
            int(row["telegram_id"])
            for row in self.discounts
            if row["used_at"] is None
            and (row["expires_at"] is None or row["expires_at"] > now)
        }
        active_ids.update(
            row["referrer_telegram_id"]
            for row in self.referrals
            if not row["redeemed_at"]
        )
        sessions = sum(
            1 for s in self.cabinet_sessions.values() if s["expires_at"] > now
        )
        online_ids = {
            int(session["telegram_id"])
            for session in self.cabinet_sessions.values()
            if session["expires_at"] > now
            and session.get("last_used_at") is not None
            and session["last_used_at"] > now - timedelta(minutes=15)
        }
        return {
            "users": len(self.users),
            "active_discounts": len(active_ids),
            "sessions": sessions,
            "online": len(online_ids),
        }

    def _add_referral(
        self,
        referrer_telegram_id: int,
        invited_telegram_id: int | None,
        invited_name: str | None,
        created_by: int,
    ) -> dict[str, Any]:
        row = {
            "id": self.next_referral_id,
            "referrer_telegram_id": int(referrer_telegram_id),
            "invited_telegram_id": invited_telegram_id,
            "invited_name": invited_name,
            "created_at": datetime.now(UTC),
            "created_by": created_by,
            "redeemed_at": None,
            "usage_id": None,
        }
        self.next_referral_id += 1
        self.referrals.append(row)
        return row

    def _traffic_points(
        self,
        user_ids: set[int],
        start: Any,
    ) -> list[dict[str, Any]]:
        totals: dict[Any, int] = {}
        for row in self.traffic_daily:
            if row["remnawave_user_id"] in user_ids and row["day"] >= start:
                totals[row["day"]] = totals.get(row["day"], 0) + int(row["bytes"])
        return [{"day": day, "bytes": value} for day, value in sorted(totals.items())]

    def _referrals_for(self, telegram_id: int, limit: int) -> list[dict[str, Any]]:
        rows = [
            row
            for row in reversed(self.referrals)
            if row["referrer_telegram_id"] == telegram_id and not row["redeemed_at"]
        ]
        return [
            {
                "id": row["id"],
                "invited_telegram_id": row["invited_telegram_id"],
                "invited_name": row["invited_name"],
                "created_at": row["created_at"],
            }
            for row in rows[:limit]
        ]

    def _referral_count(self, telegram_id: int) -> int:
        return sum(
            1
            for row in self.referrals
            if row["referrer_telegram_id"] == telegram_id and not row["redeemed_at"]
        )

    def _add_usage(
        self,
        telegram_id: int,
        percent: int,
        referrals: int,
        created_by: int,
    ) -> dict[str, Any]:
        row = {
            "id": self.next_usage_id,
            "telegram_id": int(telegram_id),
            "percent": int(percent),
            "referrals": int(referrals),
            "created_at": datetime.now(UTC),
            "created_by": created_by,
        }
        self.next_usage_id += 1
        self.loyalty_usages.append(row)
        return row

    def _usage_list(self, telegram_id: Any, limit: int) -> list[dict[str, Any]]:
        rows = [
            row
            for row in self.loyalty_usages
            if telegram_id is None or row["telegram_id"] == int(telegram_id)
        ]
        return list(reversed(rows))[:limit]

    def _referral_summary(self, limit: int) -> list[dict[str, Any]]:
        grouped: dict[int, dict[str, Any]] = {}
        for row in self.referrals:
            if row["redeemed_at"]:
                continue
            item = grouped.setdefault(
                row["referrer_telegram_id"],
                {
                    "referrer_telegram_id": row["referrer_telegram_id"],
                    "people": 0,
                    "last_at": row["created_at"],
                },
            )
            item["people"] += 1
            item["last_at"] = max(item["last_at"], row["created_at"])

        rows = sorted(grouped.values(), key=lambda item: item["people"], reverse=True)
        for row in rows:
            account = self.users.get(row["referrer_telegram_id"]) or {}
            row["username"] = account.get("username")
        return rows[:limit]

    def add_referral(
        self,
        referrer_telegram_id: int,
        *,
        count: int = 1,
        invited_name: str = "друг",
        invited_telegram_id: int | None = None,
    ) -> None:
        """Помощник тестов: сразу добавить N приглашённых."""

        for _ in range(count):
            self._add_referral(
                referrer_telegram_id,
                invited_telegram_id,
                invited_name,
                0,
            )

    def _create_discount(
        self,
        telegram_id: int,
        percent: int,
        reason: str | None,
        expires_at: datetime | None,
        created_by: int,
    ) -> dict[str, Any]:
        row = {
            "id": self.next_discount_id,
            "telegram_id": int(telegram_id),
            "percent": int(percent),
            "source": "manual",
            "reason": reason,
            "created_at": datetime.now(UTC),
            "expires_at": expires_at,
            "used_at": None,
            "used_by": None,
            "created_by": created_by,
        }
        self.next_discount_id += 1
        self.discounts.append(row)
        return row

    def add_discount(
        self,
        telegram_id: int,
        percent: int,
        *,
        expires_at: datetime | None = None,
        used: bool = False,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Помощник тестов: сразу положить скидку в «базу»."""

        row = self._create_discount(telegram_id, percent, reason, expires_at, 0)
        if used:
            row["used_at"] = datetime.now(UTC)
        return row


def _flat(sql: str) -> str:
    """Схлопнуть переводы строк: сравнение фрагментов становится простым."""

    return re.sub(r"\s+", " ", sql)


def _active(
    rows: list[dict[str, Any]],
    telegram_id: int,
) -> dict[str, Any] | None:
    now = datetime.now(UTC)
    suitable = [
        row
        for row in rows
        if row["telegram_id"] == telegram_id
        and row["used_at"] is None
        and (row["expires_at"] is None or row["expires_at"] > now)
    ]
    if not suitable:
        return None
    return max(suitable, key=lambda row: (row["percent"], -row["id"]))


def _discount_page(
    rows: list[dict[str, Any]],
    *,
    limit: int,
    telegram_id: int | None,
    by_created: bool = False,
) -> list[dict[str, Any]]:
    selected = [
        row for row in rows if telegram_id is None or row["telegram_id"] == telegram_id
    ]
    key = "created_at" if by_created else "id"
    selected.sort(key=lambda row: row[key], reverse=True)
    return selected[:limit]


def _mark_used(rows: list[dict[str, Any]], discount_id: int) -> bool | None:
    for row in rows:
        if row["id"] == discount_id and row["used_at"] is None:
            row["used_at"] = datetime.now(UTC)
            return True
    return None


def _delete(rows: list[dict[str, Any]], discount_id: int) -> bool | None:
    for index, row in enumerate(rows):
        if row["id"] == discount_id:
            rows.pop(index)
            return True
    return None


def make_settings(**overrides: object) -> Settings:
    """Настройки без чтения .env: всё важное передаётся явно."""

    values: dict[str, object] = {
        "db_password": "test-password-123",
        "web_base_url": "http://testserver",
        "bot_username": "test_bot",
        "web_api_token": "test-bot-token",
        "bot_token": "123456:test-bot-token",
        "admin_telegram_ids": str(ADMIN_TELEGRAM_ID),
        # В тестах http://testserver, поэтому Secure-cookie не отправилась бы.
        "cookie_secure": False,
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> None:
    """Счётчики попыток входа общие на процесс — между тестами их сбрасываем."""

    start_limiter.reset()
    password_limiter.reset()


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


@pytest.fixture
def logged_client(client: TestClient) -> TestClient:
    """Клиент, уже вошедший в кабинет как админ."""

    login(client, ADMIN_TELEGRAM_ID, "admin_user")
    return client


def login(
    client: TestClient,
    telegram_id: int = ADMIN_TELEGRAM_ID,
    username: str | None = "admin_user",
) -> None:
    """Пройти вход целиком: start → confirm ботом → status."""

    token = client.post("/api/v1/auth/telegram/start").json()["token"]
    client.post(
        "/api/v1/auth/telegram/confirm",
        headers={"Authorization": "Bearer test-bot-token"},
        json={"token": token, "telegram_id": telegram_id, "username": username},
    )
    client.get("/api/v1/auth/telegram/status", params={"token": token})
