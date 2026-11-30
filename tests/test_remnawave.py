"""Клиент Remnawave: пагинация, кэш, ошибки — без реальной панели."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.remnawave import RemnawaveClient, RemnawaveError
from conftest import make_settings


def panel_settings(**overrides: object):
    values: dict[str, object] = {
        "remnawave_base_url": "https://panel.test",
        "remnawave_api_token": "panel-token",
    }
    values.update(overrides)
    return make_settings(**values)


def test_users_by_telegram_id_walks_cursor() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "response": {
                        "users": [{"id": 1}],
                        "hasMore": True,
                        "nextCursor": "c2",
                    }
                },
            )
        return httpx.Response(
            200,
            json={"response": {"users": [{"id": 2}], "hasMore": False}},
        )

    client = RemnawaveClient(panel_settings(), transport=httpx.MockTransport(handler))
    users = asyncio.run(client.users_by_telegram_id(123))
    asyncio.run(client.close())

    assert [user["id"] for user in users] == [1, 2]
    assert calls[0].url.params["telegramId"] == "123"
    assert calls[1].url.params["cursor"] == "c2"


def test_repeated_request_is_cached() -> None:
    counter = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        return httpx.Response(
            200,
            json={"response": {"users": [{"id": 9}], "hasMore": False}},
        )

    client = RemnawaveClient(panel_settings(), transport=httpx.MockTransport(handler))
    first = asyncio.run(client.users_by_telegram_id(1))
    second = asyncio.run(client.users_by_telegram_id(1))
    asyncio.run(client.close())

    assert counter["calls"] == 1
    assert first == second


def test_devices_and_nodes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/nodes":
            return httpx.Response(200, json={"response": [{"name": "msk"}]})
        if request.url.path.startswith("/api/hwid/devices/"):
            return httpx.Response(
                200,
                json={"response": {"devices": [{"hwid": "abc"}]}},
            )
        return httpx.Response(404)

    client = RemnawaveClient(panel_settings(), transport=httpx.MockTransport(handler))
    devices = asyncio.run(client.devices(7))
    nodes = asyncio.run(client.nodes())
    asyncio.run(client.close())

    assert devices == [{"hwid": "abc"}]
    assert nodes == [{"name": "msk"}]


def test_error_is_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    client = RemnawaveClient(panel_settings(), transport=httpx.MockTransport(handler))
    with pytest.raises(RemnawaveError) as error:
        asyncio.run(client.nodes())
    asyncio.run(client.close())

    assert error.value.status_code == 403


def test_disabled_without_credentials() -> None:
    client = RemnawaveClient(make_settings())

    assert client.enabled is False
    asyncio.run(client.close())
