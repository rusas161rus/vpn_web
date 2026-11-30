"""Трафик по дням: снимки счётчика, сбросы и серия за период."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app import traffic
from conftest import FakeDatabase

MSK = "Europe/Moscow"


class FakePanel:
    """Заглушка клиента панели: отдаёт заранее заданные подписки."""

    def __init__(self, users: list[dict[str, Any]]) -> None:
        self._users = users

    async def users_stream(self) -> list[dict[str, Any]]:
        return self._users


def subscription(user_id: int = 7, used: int = 0, telegram_id: Any = 123456789) -> dict:
    return {
        "id": user_id,
        "telegramId": telegram_id,
        "userTraffic": {"usedTrafficBytes": used},
    }


def today() -> Any:
    return datetime.now(ZoneInfo(MSK)).date()


def test_first_sample_sets_baseline(fake_db: FakeDatabase) -> None:
    result = asyncio.run(
        traffic.sample(fake_db, FakePanel([subscription(used=1000)]), MSK)
    )

    assert result == {"subscriptions": 1, "updated": 0}
    assert fake_db.traffic_state[7] == 1000
    assert fake_db.traffic_daily == []


def test_second_sample_writes_delta(fake_db: FakeDatabase) -> None:
    asyncio.run(traffic.sample(fake_db, FakePanel([subscription(used=1000)]), MSK))
    asyncio.run(traffic.sample(fake_db, FakePanel([subscription(used=1500)]), MSK))

    assert fake_db.traffic_state[7] == 1500
    assert fake_db.traffic_daily == [
        {"remnawave_user_id": 7, "day": today(), "bytes": 500}
    ]


def test_reset_does_not_add_traffic(fake_db: FakeDatabase) -> None:
    asyncio.run(traffic.sample(fake_db, FakePanel([subscription(used=5000)]), MSK))
    asyncio.run(traffic.sample(fake_db, FakePanel([subscription(used=100)]), MSK))

    assert fake_db.traffic_daily == []
    assert fake_db.traffic_state[7] == 100


def test_unlinked_subscriptions_are_skipped(fake_db: FakeDatabase) -> None:
    result = asyncio.run(
        traffic.sample(
            fake_db,
            FakePanel([subscription(user_id=8, used=10, telegram_id=None)]),
            MSK,
        )
    )

    assert result == {"subscriptions": 0, "updated": 0}
    assert fake_db.traffic_state == {}


def test_series_fills_missing_days(fake_db: FakeDatabase) -> None:
    current = today()
    fake_db.traffic_daily = [
        {"remnawave_user_id": 7, "day": current, "bytes": 300},
        {"remnawave_user_id": 7, "day": current - timedelta(days=2), "bytes": 100},
    ]

    points = asyncio.run(traffic.series(fake_db, [7], 5, MSK))

    assert len(points) == 5
    assert points[-1]["bytes"] == 300
    assert points[-3]["bytes"] == 100
    assert points[0]["bytes"] == 0


def test_series_sums_all_subscriptions(fake_db: FakeDatabase) -> None:
    current = today()
    fake_db.traffic_daily = [
        {"remnawave_user_id": 7, "day": current, "bytes": 300},
        {"remnawave_user_id": 9, "day": current, "bytes": 400},
    ]

    points = asyncio.run(traffic.series(fake_db, [7, 9], 3, MSK))

    assert points[-1]["bytes"] == 700


def test_series_without_subscriptions(fake_db: FakeDatabase) -> None:
    assert asyncio.run(traffic.series(fake_db, [], 14, MSK)) == []


def test_baseline_does_not_add_traffic(fake_db: FakeDatabase) -> None:
    """Первый замер после старта: прирост за простой неизвестен."""

    fake_db.traffic_state[7] = 5000
    result = asyncio.run(
        traffic.sample(
            fake_db,
            FakePanel([subscription(used=9000)]),
            MSK,
            baseline=True,
        )
    )

    assert result["updated"] == 0
    assert fake_db.traffic_state[7] == 9000
    assert fake_db.traffic_daily == []
