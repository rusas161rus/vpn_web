"""Кабинет с данными панели: подписка, устройства, сервера."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from app.main import create_app
from app.remnawave import RemnawaveError
from conftest import ADMIN_TELEGRAM_ID, FakeDatabase, login, make_settings

SUBSCRIPTION = {
    "id": 7,
    "telegramId": ADMIN_TELEGRAM_ID,
    "username": "ivan_vpn",
    "status": "ACTIVE",
    "expireAt": "2026-12-31T20:59:59.000Z",
    "trafficLimitBytes": 10 * 1024**3,
    "userTraffic": {"usedTrafficBytes": 3 * 1024**3},
    "subscriptionUrl": "https://sub.example.com/abcdef",
}

DEVICE = {
    "hwid": "abc",
    "deviceModel": "iPhone 15",
    "platform": "iOS",
    "osVersion": "18.1",
    "createdAt": "2026-11-01T10:00:00.000Z",
    "updatedAt": "2026-11-30T18:30:00.000Z",
}

NODE = {
    "uuid": "11111111-2222-3333-4444-555555555555",
    "name": "Амстердам",
    "countryCode": "NL",
    "isConnected": True,
    "usersOnline": 12,
    "isTrafficTrackingActive": True,
    "trafficLimitBytes": 20 * 1024**3,
    "trafficUsedBytes": 5 * 1024**3,
    "system": {
        "stats": {
            "memoryUsed": 1024**3,
            "memoryFree": 3 * 1024**3,
            "loadAvg": [0.42],
            "interface": {"rxBytesPerSec": 1_500_000, "txBytesPerSec": 500_000},
        }
    },
}


class FakePanel:
    """Заглушка RemnawaveClient."""

    def __init__(
        self,
        *,
        fail: bool = False,
        empty: bool = False,
        status: str = "ACTIVE",
    ) -> None:
        self.enabled = True
        self.fail = fail
        self.empty = empty
        self.status = status
        self.forgotten = 0

    def forget_user(self, telegram_id: int) -> None:
        self.forgotten += 1

    async def users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        if self.fail:
            raise RemnawaveError(500, "панель недоступна")
        if self.empty:
            return []
        return [{**SUBSCRIPTION, "status": self.status}]

    async def devices(self, user_id: int) -> list[dict[str, Any]]:
        return [DEVICE]

    async def nodes(self) -> list[dict[str, Any]]:
        if self.fail:
            raise RemnawaveError(500, "панель недоступна")
        return [NODE]

    async def user_bandwidth(
        self,
        user_id: int,
        start: Any,
        end: Any,
    ) -> dict[str, Any]:
        # Пустой отчёт — кабинет возьмёт наши собственные снимки трафика.
        return {}

    async def close(self) -> None:
        return None


@contextmanager
def cabinet_client(
    panel: FakePanel | None = None,
    db: FakeDatabase | None = None,
) -> Iterator[TestClient]:
    """Приложение с заглушкой БД и (опционально) заглушкой панели."""

    app = create_app(  # type: ignore[arg-type]
        make_settings(),
        database=db or FakeDatabase(),
        remnawave=panel,
    )
    with TestClient(app) as client:
        login(client)
        yield client


def test_cabinet_shows_subscription_and_devices() -> None:
    with cabinet_client(FakePanel()) as client:
        page = client.get("/cabinet")

    assert page.status_code == 200
    assert "ivan_vpn" in page.text
    assert "активна" in page.text
    assert "3.00 ГБ" in page.text
    assert "10.00 ГБ" in page.text
    assert "<progress" in page.text
    assert "iPhone 15" in page.text
    assert "iOS 18.1" in page.text
    assert "добавлено 01.11.2026 13:00" in page.text
    assert "обновлено 30.11.2026 21:30" in page.text


def test_cabinet_shows_servers() -> None:
    with cabinet_client(FakePanel()) as client:
        page = client.get("/cabinet")

    assert "Амстердам" in page.text
    assert "онлайн" in page.text
    # Скорость канала: (1 500 000 + 500 000) байт/с × 8 = 16 Мбит/с
    assert "16.0 Мбит/с" in page.text
    # Лимит трафика ноды: 5 ГБ из 20 ГБ
    assert "5.00 ГБ / 20.00 ГБ" in page.text


def test_cabinet_survives_panel_failure() -> None:
    with cabinet_client(FakePanel(fail=True)) as client:
        page = client.get("/cabinet")

    assert page.status_code == 200
    assert "недоступна" in page.text


def test_cabinet_denies_telegram_missing_in_panel() -> None:
    """Telegram удалили из панели — вход в кабинет закрыт."""

    with cabinet_client(FakePanel(empty=True)) as client:
        page = client.get("/cabinet")

        assert page.status_code == 403
        assert "не найден в панели" in page.text
        assert "Обратитесь к администратору" in page.text
        # Сессия удалена: следующий заход снова на форму входа.
        again = client.get("/cabinet", follow_redirects=False)
        assert again.status_code == 303
        assert again.headers["location"] == "/login"


def test_cabinet_data_is_closed_without_panel_user() -> None:
    with cabinet_client(FakePanel(empty=True)) as client:
        nodes = client.get("/cabinet/nodes.json")
        traffic_json = client.get("/cabinet/traffic.json")

    assert nodes.status_code == 403
    assert traffic_json.status_code == 403


def test_cabinet_warns_about_expired_subscription() -> None:
    with cabinet_client(FakePanel(status="EXPIRED")) as client:
        page = client.get("/cabinet")

    assert page.status_code == 200
    assert "Подписка сейчас не работает" in page.text
    assert "истекла" in page.text
    assert "обратитесь к администратору, чтобы продлить" in page.text


def test_cabinet_warns_about_disabled_subscription() -> None:
    with cabinet_client(FakePanel(status="DISABLED")) as client:
        page = client.get("/cabinet")

    assert page.status_code == 200
    assert "деактивирована" in page.text
    assert "обратитесь к администратору" in page.text.lower()


def test_cabinet_fresh_bypasses_cache() -> None:
    """«Проверить снова» не ждёт TTL: сбрасываем кэш по человеку."""

    panel = FakePanel(status="ACTIVE")
    with cabinet_client(panel) as client:
        page = client.get("/cabinet?fresh=1")

    assert page.status_code == 200
    assert panel.forgotten == 1


def test_cabinet_without_panel_shows_setup_hint() -> None:
    with cabinet_client(None) as client:
        page = client.get("/cabinet")

    assert "не настроена" in page.text


def test_cabinet_shows_daily_traffic() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    db = FakeDatabase()
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    db.traffic_daily.append(
        {"remnawave_user_id": 7, "day": today, "bytes": 2 * 1024**3}
    )

    with cabinet_client(FakePanel(), db) as client:
        page = client.get("/cabinet")

    assert "Трафик по дням" in page.text
    assert "2.00 ГБ" in page.text


def test_cabinet_without_traffic_shows_hint() -> None:
    """Нет ни одного замера — показываем подсказку, а не 14 нулей."""

    with cabinet_client(FakePanel()) as client:
        page = client.get("/cabinet")

    assert "Трафик по дням копится" in page.text
    assert "traffic__row" not in page.text


def test_cabinet_shows_subscription_link() -> None:
    with cabinet_client(FakePanel()) as client:
        page = client.get("/cabinet")

    assert "Ссылка подписки" in page.text
    assert "https://sub.example.com/abcdef" in page.text


def test_cabinet_traffic_newest_first() -> None:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    db = FakeDatabase()
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    earlier = today - timedelta(days=2)
    db.traffic_daily = [
        {"remnawave_user_id": 7, "day": earlier, "bytes": 1024**3},
        {"remnawave_user_id": 7, "day": today, "bytes": 2 * 1024**3},
    ]

    with cabinet_client(FakePanel(), db) as client:
        page = client.get("/cabinet")

    marker = 'traffic__day">'
    start = page.text.index(marker) + len(marker)
    assert page.text[start : start + 5] == today.strftime("%d.%m")


def test_cabinet_nodes_json() -> None:
    with cabinet_client(FakePanel()) as client:
        response = client.get("/cabinet/nodes.json")

    assert response.status_code == 200
    node = response.json()["nodes"][0]
    assert node["speed"] == "16.0 Мбит/с"
    assert node["traffic"] == "5.00 ГБ / 20.00 ГБ"
    assert node["uuid"] == NODE["uuid"]


def test_cabinet_nodes_json_requires_login(client: TestClient) -> None:
    response = client.get("/cabinet/nodes.json")

    assert response.status_code == 401


def test_cabinet_has_live_nodes_markup() -> None:
    with cabinet_client(FakePanel()) as client:
        page = client.get("/cabinet")

    assert f'data-node="{NODE["uuid"]}"' in page.text
    assert 'data-field="speed"' in page.text
    assert "cabinet.js" in page.text


class InviteePanel:
    """Панель, которая знает подписку приглашённого."""

    enabled = True

    async def users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        if telegram_id == 555000111:
            return [{"id": 57, "username": "friend_sub"}]
        # Владелец кабинета тоже должен быть в панели, иначе вход закрыт.
        return [{**SUBSCRIPTION, "id": 7, "username": "ivan_vpn"}]

    async def devices(self, user_id: int) -> list[dict[str, Any]]:
        return []

    async def nodes(self) -> list[dict[str, Any]]:
        return []

    async def user_bandwidth(self, user_id: int, start: Any, end: Any) -> dict:
        return {}

    async def close(self) -> None:
        return None


def test_cabinet_shows_invited_people(fake_db: FakeDatabase) -> None:
    fake_db.add_referral(
        ADMIN_TELEGRAM_ID,
        count=1,
        invited_name="Иван",
        invited_telegram_id=555000111,
    )

    with cabinet_client(InviteePanel(), fake_db) as client:
        page = client.get("/cabinet")

    assert "Приглашённые" in page.text
    assert "Иван" in page.text
    assert "Telegram ID 555000111" in page.text
    assert "подписка friend_sub" in page.text
    # Видно, когда пригласили: дата в местном времени.
    assert re.search(r"приглашён\s+\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}", page.text)


def test_cabinet_traffic_json() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    db = FakeDatabase()
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    db.traffic_daily = [{"remnawave_user_id": 7, "day": today, "bytes": 1024**3}]

    with cabinet_client(FakePanel(), db) as client:
        response = client.get("/cabinet/traffic.json")

    assert response.status_code == 200
    data = response.json()
    assert data["rows"][0]["iso"] == today.isoformat()
    assert data["rows"][0]["human"] == "1.00 ГБ"
    assert data["total"] == "1.00 ГБ"


def test_cabinet_traffic_json_requires_login(client: TestClient) -> None:
    response = client.get("/cabinet/traffic.json")

    assert response.status_code == 401
