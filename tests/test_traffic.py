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


class BandwidthPanel:
    """Заглушка отчёта панели по трафику пользователя."""

    enabled = True

    def __init__(self, response: dict[str, Any], *, fail: bool = False) -> None:
        self._response = response
        self._fail = fail

    async def user_bandwidth(self, user_id: int, start: Any, end: Any) -> dict:
        if self._fail:
            from app.remnawave import RemnawaveError

            raise RemnawaveError(500, "панель недоступна")
        return self._response


def test_panel_history_is_used(fake_db: FakeDatabase) -> None:
    current = today()
    start = current - timedelta(days=2)
    panel = BandwidthPanel(
        {
            "categories": [start.isoformat(), (start + timedelta(days=1)).isoformat()],
            "sparklineData": [100, 200],
        }
    )

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 3, MSK))

    assert len(points) == 3
    assert points[0]["bytes"] == 100
    assert points[1]["bytes"] == 200
    assert points[2]["bytes"] == 0


def test_panel_history_sums_series_without_sparkline(fake_db: FakeDatabase) -> None:
    current = today()
    panel = BandwidthPanel(
        {
            "categories": [current.isoformat()],
            "series": [{"data": [100]}, {"data": [200]}],
        }
    )

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 1, MSK))

    assert points[0]["bytes"] == 300


def test_panel_history_parses_short_month_names(fake_db: FakeDatabase) -> None:
    current = today()
    label = f"{current.day} {current.strftime('%b')}"
    panel = BandwidthPanel({"categories": [label], "sparklineData": [42]})

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 1, MSK))

    assert points[0]["bytes"] == 42


def test_panel_failure_falls_back_to_samples(fake_db: FakeDatabase) -> None:
    current = today()
    fake_db.traffic_daily = [{"remnawave_user_id": 7, "day": current, "bytes": 500}]
    panel = BandwidthPanel({}, fail=True)

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 3, MSK))

    assert points[-1]["bytes"] == 500


def test_empty_panel_report_falls_back_to_samples(fake_db: FakeDatabase) -> None:
    current = today()
    fake_db.traffic_daily = [{"remnawave_user_id": 7, "day": current, "bytes": 700}]

    points = asyncio.run(
        traffic.series_for_users(fake_db, BandwidthPanel({}), [7], 3, MSK)
    )

    assert points[-1]["bytes"] == 700


def test_today_is_patched_with_samples(fake_db: FakeDatabase) -> None:
    """Панель считает дни по UTC: до 03:00 МСК сегодняшний день у неё пуст."""

    current = today()
    fake_db.traffic_daily = [{"remnawave_user_id": 7, "day": current, "bytes": 700}]
    panel = BandwidthPanel({"categories": [current.isoformat()], "sparklineData": [0]})

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 1, MSK))

    assert points[-1]["bytes"] == 700


def test_panel_value_wins_when_bigger(fake_db: FakeDatabase) -> None:
    current = today()
    fake_db.traffic_daily = [{"remnawave_user_id": 7, "day": current, "bytes": 700}]
    panel = BandwidthPanel(
        {"categories": [current.isoformat()], "sparklineData": [900]}
    )

    points = asyncio.run(traffic.series_for_users(fake_db, panel, [7], 1, MSK))

    assert points[-1]["bytes"] == 900
