"""Клиент API Remnawave: только чтение.

Панель — источник истины по подпискам, трафику и устройствам. Веб ничего
в ней не меняет: перевыпуск и удаление устройств остаются в боте, чтобы
опасные действия шли через подтверждение в Telegram.

Ответы панели кэшируются на `REMNAWAVE_CACHE_TTL_SECONDS` (по умолчанию 60),
поэтому страница не дёргает API на каждое обновление.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any

import httpx

from app.cache import TTLCache
from app.config import Settings

logger = logging.getLogger(__name__)

# Повторяем GET только на эти ответы: остальные — ошибка клиента.
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}

MAX_PAGES = 50

# Ноды нужны кабинету в живую: таблица серверов обновляется раз в 20 секунд,
# поэтому кэш нод короче общего (60 секунд).
NODES_CACHE_TTL = 15.0

# Статус подписки меняют в панели руками, и человек ждёт результата сразу.
# Держим кэш по Telegram ID короче общего: 20 секунд вместо 60.
STATUS_CACHE_TTL = 20.0


class RemnawaveError(RuntimeError):
    """Панель ответила ошибкой или недоступна."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Remnawave ({status_code}): {message}")
        self.status_code = status_code
        self.message = message


class RemnawaveClient:
    """Тонкая обёртка над REST API панели."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._cache = TTLCache(settings.remnawave_cache_ttl_seconds)
        self._client: httpx.AsyncClient | None = None

    @property
    def enabled(self) -> bool:
        """Клиент работает только если заданы адрес и токен панели."""

        return bool(
            self._settings.remnawave_base_url and self._settings.remnawave_api_token
        )

    def _http(self) -> httpx.AsyncClient:
        """HTTP-клиент создаётся лениво.

        Создание SSL-контекста стоит ~0.2 с, и платить за это при каждом
        старте незачем: без настроенной панели клиент вообще не нужен.
        """

        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=(self._settings.remnawave_base_url or "").rstrip("/"),
                headers={
                    "Authorization": f"Bearer {self._settings.remnawave_api_token}"
                },
                verify=self._settings.remnawave_verify_tls,
                timeout=httpx.Timeout(
                    self._settings.remnawave_timeout_seconds,
                    connect=5.0,
                ),
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        """Закрыть соединения при остановке приложения."""

        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET с повторами; изменяющих запросов здесь нет по определению."""

        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                response = await self._http().get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt == attempts:
                    raise RemnawaveError(0, f"сеть: {exc}") from exc
                logger.warning(
                    "Remnawave %s: %s, попытка %s/%s", path, exc, attempt, attempts
                )
            else:
                if response.status_code < 400:
                    return response.json()
                if response.status_code in RETRYABLE_STATUSES and attempt < attempts:
                    logger.warning(
                        "Remnawave %s: HTTP %s, попытка %s/%s",
                        path,
                        response.status_code,
                        attempt,
                        attempts,
                    )
                else:
                    raise RemnawaveError(response.status_code, response.text[:300])

            await asyncio.sleep(0.5 * attempt)

        raise RemnawaveError(0, "исчерпаны попытки запроса")

    async def _users(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Все подписки по фильтру, с обходом курсоров."""

        users: list[dict[str, Any]] = []
        cursor: str | None = None

        for _ in range(MAX_PAGES):
            page_params = {**params, "size": 250}
            if cursor:
                page_params["cursor"] = cursor

            data = await self._get("/api/users/stream", page_params)
            page = (data or {}).get("response") or {}
            users.extend(page.get("users") or [])

            cursor = page.get("nextCursor")
            if not page.get("hasMore") or not cursor:
                break

        return users

    async def users_by_telegram_id(self, telegram_id: int) -> list[dict[str, Any]]:
        """Подписки, привязанные к Telegram ID кабинета."""

        return await self._cache.get(
            f"tg:{telegram_id}",
            lambda: self._users({"telegramId": str(telegram_id)}),
            ttl=STATUS_CACHE_TTL,
        )

    def forget_user(self, telegram_id: int) -> None:
        """Сбросить кэш по человеку: статус в панели только что изменили."""

        self._cache.discard(f"tg:{telegram_id}")

    async def users_stream(self) -> list[dict[str, Any]]:
        """Все подписки панели (понадобится для снимков трафика)."""

        return await self._cache.get("users", lambda: self._users({}))

    async def devices(self, user_id: int) -> list[dict[str, Any]]:
        """Устройства (HWID) одной подписки."""

        async def load() -> list[dict[str, Any]]:
            data = await self._get(f"/api/hwid/devices/{user_id}")
            return ((data or {}).get("response") or {}).get("devices") or []

        return await self._cache.get(f"devices:{user_id}", load)

    async def nodes(self) -> list[dict[str, Any]]:
        """Ноды панели: состояние, онлайн, нагрузка.

        Кэш короче общего: кабинет обновляет таблицу серверов в живую.
        """

        async def load() -> list[dict[str, Any]]:
            data = await self._get("/api/nodes")
            return (data or {}).get("response") or []

        return await self._cache.get("nodes", load, ttl=NODES_CACHE_TTL)

    async def user_bandwidth(
        self,
        user_id: int,
        start: date,
        end: date,
    ) -> dict[str, Any]:
        """Трафик пользователя по дням из панели.

        Панель хранит историю с дневной гранулярностью (UTC), поэтому
        в кабинете можно показать график сразу, не дожидаясь замеров.
        """

        async def load() -> dict[str, Any]:
            data = await self._get(
                f"/api/bandwidth-stats/users/{user_id}",
                params={"start": start.isoformat(), "end": end.isoformat()},
            )
            return (data or {}).get("response") or {}

        return await self._cache.get(
            f"bandwidth:{user_id}:{start}:{end}",
            load,
        )
