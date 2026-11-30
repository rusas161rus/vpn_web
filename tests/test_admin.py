"""Админка: доступ, CSRF, скидки, флаги бота и журнал действий."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from conftest import ADMIN_TELEGRAM_ID, FakeDatabase, login, make_settings

BOT_HEADERS = {"Authorization": "Bearer test-bot-token"}


def csrf(client: TestClient) -> str:
    """Открыть страницу админки и забрать CSRF-токен из cookie."""

    client.get("/admin")
    return client.cookies.get("vpn_csrf") or ""


def create_discount(
    client: TestClient,
    *,
    telegram_id: str = str(ADMIN_TELEGRAM_ID),
    percent: str = "15",
    reason: str = "Лояльность",
    expires_at: str = "",
) -> object:
    return client.post(
        "/admin/discounts",
        data={
            "csrf": csrf(client),
            "telegram_id": telegram_id,
            "percent": percent,
            "reason": reason,
            "expires_at": expires_at,
        },
        follow_redirects=False,
    )


# --- Доступ ---


def test_admin_requires_login(client: TestClient) -> None:
    response = client.get("/admin", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_non_admin_is_forbidden(fake_db: FakeDatabase) -> None:
    app = create_app(  # type: ignore[arg-type]
        make_settings(admin_telegram_ids="999"),
        database=fake_db,
    )
    with TestClient(app) as client:
        login(client)
        response = client.get("/admin")

    assert response.status_code == 403
    assert "только администраторам" in response.text


def test_dashboard_renders(logged_client: TestClient) -> None:
    response = logged_client.get("/admin")

    assert response.status_code == 200
    assert "Админка" in response.text
    assert "Перевыпуск подписки" in response.text


# --- Скидки ---


def test_create_discount(logged_client: TestClient, fake_db: FakeDatabase) -> None:
    response = create_discount(logged_client)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/discounts?ok=created")
    assert len(fake_db.discounts) == 1
    assert fake_db.discounts[0]["percent"] == 15

    bot = logged_client.get(
        f"/api/v1/discounts/by-telegram/{ADMIN_TELEGRAM_ID}",
        headers=BOT_HEADERS,
    ).json()
    assert bot["has_discount"] is True
    assert bot["percent"] == 15


def test_create_discount_requires_csrf(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    logged_client.get("/admin")

    response = logged_client.post(
        "/admin/discounts",
        data={
            "csrf": "подделка",
            "telegram_id": str(ADMIN_TELEGRAM_ID),
            "percent": "15",
        },
    )

    assert response.status_code == 403
    assert fake_db.discounts == []


def test_create_discount_validates_percent(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = create_discount(logged_client, percent="150")

    assert response.status_code == 400
    assert "1 до 100" in response.text
    assert fake_db.discounts == []


def test_create_discount_validates_telegram_id(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = create_discount(logged_client, telegram_id="не число")

    assert response.status_code == 400
    assert fake_db.discounts == []


def test_create_discount_validates_date(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = create_discount(logged_client, expires_at="31.12.2026")

    assert response.status_code == 400
    assert "2026-12-31" in response.text
    assert fake_db.discounts == []


def test_discount_can_be_created_for_unknown_user(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    """Скидку выдают и тому, кто ещё не заходил в кабинет."""

    response = create_discount(logged_client, telegram_id="555000111")

    assert response.status_code == 303
    assert fake_db.discounts[0]["telegram_id"] == 555000111


def test_mark_discount_used(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 20)
    discount_id = fake_db.discounts[0]["id"]

    response = logged_client.post(
        f"/admin/discounts/{discount_id}/use",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=used")
    assert fake_db.discounts[0]["used_at"] is not None

    bot = logged_client.get(
        f"/api/v1/discounts/by-telegram/{ADMIN_TELEGRAM_ID}",
        headers=BOT_HEADERS,
    ).json()
    assert bot["has_discount"] is False


def test_mark_used_twice_reports_nothing(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 20, used=True)

    response = logged_client.post(
        f"/admin/discounts/{fake_db.discounts[0]['id']}/use",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.headers["location"].endswith("ok=nothing")


def test_delete_discount(logged_client: TestClient, fake_db: FakeDatabase) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 20)

    response = logged_client.post(
        f"/admin/discounts/{fake_db.discounts[0]['id']}/delete",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert fake_db.discounts == []


def test_discounts_page_filters_by_telegram_id(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 10, reason="свой")
    fake_db.add_discount(555000111, 20, reason="чужой")

    page = logged_client.get(f"/admin/discounts?telegram_id={ADMIN_TELEGRAM_ID}")

    assert page.status_code == 200
    assert "свой" in page.text
    assert "чужой" not in page.text


def test_cabinet_shows_active_discount(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 25, reason="Лояльность")

    page = logged_client.get("/cabinet")

    assert page.status_code == 200
    assert "25%" in page.text
    assert "Лояльность" in page.text


# --- Флаги бота ---


def test_flags_are_saved(logged_client: TestClient, fake_db: FakeDatabase) -> None:
    response = logged_client.post(
        "/admin/flags",
        data={"csrf": csrf(logged_client), "device_monitor": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=flags")

    config = logged_client.get("/api/v1/bot/config", headers=BOT_HEADERS).json()
    assert config["flags"] == {"reissue": False, "device_monitor": True}
    assert config["maintenance"] is False
    assert config["updated_at"] is not None


def test_maintenance_is_saved(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = logged_client.post(
        "/admin/flags",
        data={
            "csrf": csrf(logged_client),
            "reissue": "1",
            "device_monitor": "1",
            "maintenance": "1",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    config = logged_client.get("/api/v1/bot/config", headers=BOT_HEADERS).json()
    assert config["maintenance"] is True


def test_flags_require_csrf(logged_client: TestClient) -> None:
    logged_client.get("/admin")

    response = logged_client.post("/admin/flags", data={"reissue": "1"})

    assert response.status_code == 403


# --- Журнал ---


def test_actions_are_audited(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    create_discount(logged_client)
    logged_client.post(
        "/admin/flags",
        data={"csrf": csrf(logged_client), "reissue": "1", "device_monitor": "1"},
        follow_redirects=False,
    )

    actions = [entry["action"] for entry in fake_db.audit]
    assert actions == ["discount.create", "bot.flags"]
    assert fake_db.audit[0]["admin_telegram_id"] == ADMIN_TELEGRAM_ID

    page = logged_client.get("/admin")
    assert "discount.create" in page.text


def test_dashboard_links_to_discounts(logged_client: TestClient) -> None:
    """Ссылка на скидки должна быть в шапке: иначе до формы не добраться."""

    page = logged_client.get("/admin")

    assert 'href="/admin/discounts"' in page.text
    assert "Скидки" in page.text


def test_navigation_order(logged_client: TestClient) -> None:
    page = logged_client.get("/admin").text

    cabinet = page.index('href="/cabinet"')
    admin = page.index('href="/admin"')
    discounts = page.index('href="/admin/discounts"')

    assert cabinet < admin < discounts


def test_loyalty_tab_redirects_to_discounts(logged_client: TestClient) -> None:
    """Отдельной вкладки «Лояльность» больше нет — она часть «Скидок»."""

    response = logged_client.get("/admin/loyalty", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/discounts"


def test_history_merges_manual_and_referrals(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 15, reason="Ручная")
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=1)

    page = logged_client.get("/admin/discounts")

    assert "ручная" in page.text
    assert "приглашение" in page.text
    assert "+10%" in page.text


def test_summary_shows_both_sources(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)  # 20%
    fake_db.add_discount(ADMIN_TELEGRAM_ID, 50)

    page = logged_client.get("/admin/discounts")

    assert "−20%" in page.text  # за друзей
    assert "−50%" in page.text  # итого — берём большую


class Panel:
    """Заглушка панели: одна подписка с именем и id."""

    enabled = True

    async def users_stream(self) -> list[dict[str, object]]:
        return [
            {
                "id": 42,
                "telegramId": ADMIN_TELEGRAM_ID,
                "username": "ivan_vpn",
            }
        ]

    async def close(self) -> None:
        return None


def test_summary_shows_subscription_from_panel(fake_db: FakeDatabase) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)
    app = create_app(  # type: ignore[arg-type]
        make_settings(),
        database=fake_db,
        remnawave=Panel(),
    )

    with TestClient(app) as client:
        login(client)
        page = client.get("/admin/discounts")

    assert "ivan_vpn" in page.text
    assert "<td>42</td>" in page.text


def test_summary_and_history_limited_to_ten(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    for index in range(12):
        fake_db.add_referral(100000 + index, count=1)

    page = logged_client.get("/admin/discounts")

    assert page.text.count("Показаны 10 из 12") == 2


def test_summary_expands(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    for index in range(12):
        fake_db.add_referral(100000 + index, count=1)

    page = logged_client.get("/admin/discounts?rows=1")

    assert "Свернуть до 10" in page.text
    assert "Показаны 10 из 12" in page.text


def test_history_expands(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    for index in range(12):
        fake_db.add_referral(100000 + index, count=1)

    page = logged_client.get("/admin/discounts?history=1")

    assert "Все 12." in page.text
    assert "Показаны 10 из 12" in page.text


def test_filter_is_kept_when_expanding(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=11)
    fake_db.add_referral(555000111, count=2)

    page = logged_client.get(f"/admin/discounts?telegram_id={ADMIN_TELEGRAM_ID}")

    assert f"telegram_id={ADMIN_TELEGRAM_ID}" in page.text
    assert "history=1" in page.text
    assert "Показаны 10 из 11" in page.text


def test_pages_include_scroll_restore(client: TestClient) -> None:
    page = client.get("/login")

    assert "scroll.js" in page.text


def test_journal_shows_only_thirty_events(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    from datetime import UTC, datetime

    for index in range(40):
        fake_db.audit.append(
            {
                "id": index + 1,
                "admin_telegram_id": ADMIN_TELEGRAM_ID,
                "action": "test.event",
                "payload": {"index": index},
                "created_at": datetime.now(UTC),
            }
        )

    page = logged_client.get("/admin")

    assert page.text.count('<td class="mono">') == 30


def test_active_discounts_counts_referrals(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    import re

    fake_db.add_referral(ADMIN_TELEGRAM_ID, count=2)

    page = logged_client.get("/admin")

    match = re.search(
        r'stat__value">(\d+)</span>\s*'
        r'<span class="stat__label">активных скидок</span>',
        page.text,
    )
    assert match is not None
    assert match.group(1) == "1"


def test_dashboard_shows_online_count(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    """«Онлайн» — люди с недавней активностью, а не все открытые сессии."""

    import re
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    fake_db.users[555000111] = {
        "telegram_id": 555000111,
        "username": "friend",
        "first_seen_at": now,
        "last_seen_at": now,
    }
    fake_db.cabinet_sessions["stale"] = {
        "telegram_id": 555000111,
        "created_at": now,
        "expires_at": now + timedelta(days=14),
        # Сессия жива, но человек заходил два часа назад.
        "last_used_at": now - timedelta(hours=2),
    }

    page = logged_client.get("/admin")

    online = re.search(
        r'stat__value">(\d+)</span>\s*<span class="stat__label">онлайн сейчас</span>',
        page.text,
    )
    sessions = re.search(
        r'stat__value">(\d+)</span>\s*<span class="stat__label">сессий</span>',
        page.text,
    )

    assert online is not None and online.group(1) == "1"
    assert sessions is not None and sessions.group(1) == "2"


def test_announcement_saved_and_shown(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "1 декабря работы с 3:00 до 5:00"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("ok=announcement_saved")
    assert fake_db.announcement["body"] == "1 декабря работы с 3:00 до 5:00"
    assert "1 декабря работы с 3:00 до 5:00" in logged_client.get("/cabinet").text
    assert fake_db.audit[-1]["action"] == "announcement.save"


def test_announcement_is_edited(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "Старое"},
    )
    logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "Новое"},
    )

    cabinet = logged_client.get("/cabinet")

    assert "Новое" in cabinet.text
    assert "Старое" not in cabinet.text


def test_announcement_deleted(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "Текст"},
    )

    response = logged_client.post(
        "/admin/announcement/delete",
        data={"csrf": csrf(logged_client)},
        follow_redirects=False,
    )

    assert response.headers["location"].endswith("ok=announcement_deleted")
    assert fake_db.announcement is None
    assert "notice__text" not in logged_client.get("/cabinet").text
    assert fake_db.audit[-1]["action"] == "announcement.delete"


def test_announcement_empty_is_rejected(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    response = logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "   "},
        follow_redirects=False,
    )

    assert response.headers["location"].endswith("err=announcement")
    assert fake_db.announcement is None


def test_announcement_seen_by_other_user(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "Общее сообщение"},
    )

    app = create_app(  # type: ignore[arg-type]
        make_settings(),
        database=fake_db,
    )
    with TestClient(app) as client:
        login(client, telegram_id=555000111, username="other_user")
        cabinet = client.get("/cabinet")

    assert "Общее сообщение" in cabinet.text


def test_dashboard_shows_announcement_field(
    logged_client: TestClient,
    fake_db: FakeDatabase,
) -> None:
    logged_client.post(
        "/admin/announcement",
        data={"csrf": csrf(logged_client), "text": "Текущее сообщение"},
    )

    page = logged_client.get("/admin")

    assert "Текущее сообщение" in page.text
    assert 'name="text"' in page.text


class PanelWithSubscriptions:
    """Две подписки: пригласивший и приглашённый."""

    enabled = True

    async def users_stream(self) -> list[dict[str, object]]:
        return [
            {"id": 42, "telegramId": ADMIN_TELEGRAM_ID, "username": "admin_sub"},
            {"id": 57, "telegramId": 555000111, "username": "friend_sub"},
        ]

    async def close(self) -> None:
        return None


def test_history_shows_both_subscriptions(fake_db: FakeDatabase) -> None:
    fake_db.add_referral(
        ADMIN_TELEGRAM_ID,
        count=1,
        invited_name="Иван",
        invited_telegram_id=555000111,
    )
    app = create_app(  # type: ignore[arg-type]
        make_settings(),
        database=fake_db,
        remnawave=PanelWithSubscriptions(),
    )

    with TestClient(app) as client:
        login(client)
        page = client.get("/admin/discounts")

    assert "admin_sub · id 42" in page.text
    assert "friend_sub · id 57" in page.text
    assert "Приглашённый" in page.text
    assert "Комментарий" in page.text


def test_used_discount_keeps_invited_data(fake_db: FakeDatabase) -> None:
    fake_db.add_referral(
        ADMIN_TELEGRAM_ID,
        count=1,
        invited_name="Иван",
        invited_telegram_id=555000111,
    )
    app = create_app(  # type: ignore[arg-type]
        make_settings(),
        database=fake_db,
        remnawave=PanelWithSubscriptions(),
    )

    with TestClient(app) as client:
        login(client)
        client.post(
            f"/admin/discounts/loyalty/{ADMIN_TELEGRAM_ID}/use",
            data={"csrf": csrf(client)},
        )
        page = client.get("/admin/discounts")

    # Приглашение остаётся в истории с данными приглашённого,
    # но отдельной строкой «приглашение» уже не дублируется.
    assert "friend_sub · id 57" in page.text
    assert "использована" in page.text
    assert "приглашение" not in page.text
    assert "/admin/discounts/referrals/1/delete" not in page.text
