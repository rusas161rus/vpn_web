"""Трафик по дням: снимки накопительного счётчика Remnawave.

Панель не хранит историю, поэтому раз в час:
1. берём `usedTrafficBytes` по всем подпискам;
2. сравниваем с прошлым снимком из `traffic_state`;
3. прирост дописываем в `traffic_daily` за сегодняшний день (МСК).

Сброс счётчика (перевыпуск, ручной сброс в панели) виден по уменьшению
значения — прирост в такой момент неизвестен, пишем ноль и запоминаем
новое значение, чтобы дальше считать от него.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.db import Database
from app.remnawave import RemnawaveError

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 14


def _today(timezone: str) -> date:
    """Сегодняшняя дата в поясе кабинета (МСК), а не UTC."""

    return datetime.now(ZoneInfo(timezone)).date()


def _parse_day(value: str, fallback: date) -> date:
    """Дата из ответа панели: ISO или «30 Nov». Не разобрали — берём fallback."""

    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d %b", "%d %B", "%b %d", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        # «30 Nov» без года — считаем, что это текущий год.
        return (
            parsed.date().replace(year=fallback.year)
            if parsed.year == 1900
            else parsed.date()
        )
    return fallback


async def sample(
    db: Database,
    panel: Any,
    timezone: str,
    *,
    baseline: bool = False,
) -> dict[str, int]:
    """Один проход по подпискам: сохранить прирост за текущий день.

    `baseline=True` — первый замер после старта: прирост за время простоя
    неизвестен (контейнер мог стоять сутки), поэтому только запоминаем
    текущий счётчик, чтобы дальше считать от него.
    """

    users = await panel.users_stream()
    # Трафик нужен только тем, кто привязан к Telegram: остальным
    # в кабинете он не показывается.
    tracked = [user for user in users if user.get("telegramId") is not None]
    if not tracked:
        return {"subscriptions": 0, "updated": 0}

    ids = [int(user.get("id") or 0) for user in tracked]
    rows = await db.fetch(
        """
        SELECT remnawave_user_id, last_used_bytes
          FROM traffic_state
         WHERE remnawave_user_id = ANY($1::bigint[])
        """,
        ids,
    )
    previous = {
        int(row["remnawave_user_id"]): int(row["last_used_bytes"]) for row in rows
    }

    day = _today(timezone)
    updated = 0

    for user in tracked:
        user_id = int(user.get("id") or 0)
        if not user_id:
            continue

        used = int((user.get("userTraffic") or {}).get("usedTrafficBytes") or 0)
        last = previous.get(user_id)

        if baseline or last is None:
            # Первый замер — только базовая линия, прирост пока неизвестен.
            await db.execute(
                """
                INSERT INTO traffic_state (remnawave_user_id, last_used_bytes)
                VALUES ($1, $2)
                ON CONFLICT (remnawave_user_id) DO UPDATE
                   SET last_used_bytes = EXCLUDED.last_used_bytes,
                       updated_at = now()
                """,
                user_id,
                used,
            )
            continue

        delta = used - last
        if delta > 0:
            await db.execute(
                """
                INSERT INTO traffic_daily (remnawave_user_id, day, bytes)
                VALUES ($1, $2, $3)
                ON CONFLICT (remnawave_user_id, day) DO UPDATE
                   SET bytes = traffic_daily.bytes + EXCLUDED.bytes
                """,
                user_id,
                day,
                delta,
            )
        # delta < 0 — сброс счётчика: прирост неизвестен, начинаем заново.

        await db.execute(
            """
            UPDATE traffic_state
               SET last_used_bytes = $2, updated_at = now()
             WHERE remnawave_user_id = $1
            """,
            user_id,
            used,
        )
        updated += 1

    return {"subscriptions": len(tracked), "updated": updated}


async def series_for_users(
    db: Database,
    panel: Any,
    user_ids: list[int],
    days: int = DEFAULT_DAYS,
    timezone: str = "Europe/Moscow",
) -> list[dict[str, Any]]:
    """Трафик по дням: сначала история панели, иначе наши снимки.

    Панель хранит историю с дневной гранулярностью, поэтому график
    появляется сразу. Снимки (`traffic_daily`) остаются запасным
    вариантом: панель недоступна или в отчёте нет строк.
    """

    if not user_ids or days <= 0:
        return []

    if getattr(panel, "enabled", False):
        try:
            points = await _panel_series(panel, user_ids, days, timezone)
        except RemnawaveError as exc:
            logger.warning("Remnawave: статистика трафика недоступна: %s", exc)
        else:
            if sum(point["bytes"] for point in points) > 0:
                # Панель режет сутки по UTC: текущие сутки МСК у неё пустые
                # до 03:00. Дополняем сегодняшний день нашими снимками (МСК),
                # иначе клиент видит ноль вместо свежего трафика.
                if timezone != "UTC" and points:
                    today_sample = await series(db, user_ids, 1, timezone)
                    if today_sample and today_sample[-1]["day"] == points[-1]["day"]:
                        points[-1] = {
                            "day": points[-1]["day"],
                            "bytes": max(
                                points[-1]["bytes"],
                                today_sample[-1]["bytes"],
                            ),
                        }
                return points

    return await series(db, user_ids, days, timezone)


async def _panel_series(
    panel: Any,
    user_ids: list[int],
    days: int,
    timezone: str,
) -> list[dict[str, Any]]:
    """История панели: суммируем по подпискам и дням."""

    today = _today(timezone)
    start = today - timedelta(days=days - 1)
    totals: dict[date, int] = {
        start + timedelta(days=offset): 0 for offset in range(days)
    }

    for user_id in user_ids:
        response = await panel.user_bandwidth(user_id, start, today)
        categories = response.get("categories") or []
        values = response.get("sparklineData") or []

        if not values:
            values = _sum_series(response.get("series") or [])
        if not values:
            continue

        for index, value in enumerate(values):
            day = _parse_day(
                categories[index] if index < len(categories) else "",
                start + timedelta(days=index),
            )
            if day in totals:
                totals[day] += int(value or 0)

    return [{"day": day, "bytes": totals[day]} for day in sorted(totals)]


def _sum_series(series: list[dict[str, Any]]) -> list[int]:
    """Сложить данные по нодам, если панель не отдала общий ряд."""

    length = max((len(item.get("data") or []) for item in series), default=0)
    result = []
    for index in range(length):
        total = 0
        for item in series:
            data = item.get("data") or []
            if index < len(data):
                total += int(data[index] or 0)
        result.append(total)
    return result


async def series(
    db: Database,
    user_ids: list[int],
    days: int = DEFAULT_DAYS,
    timezone: str = "Europe/Moscow",
) -> list[dict[str, Any]]:
    """Расход по дням за период: ровно `days` точек, пропуски заполнены нулями."""

    if not user_ids or days <= 0:
        return []

    today = _today(timezone)
    start = today - timedelta(days=days - 1)

    rows = await db.fetch(
        """
        SELECT day, sum(bytes) AS bytes
          FROM traffic_daily
         WHERE remnawave_user_id = ANY($1::bigint[])
           AND day >= $2
         GROUP BY day
         ORDER BY day
        """,
        user_ids,
        start,
    )
    totals = {row["day"]: int(row["bytes"] or 0) for row in rows}

    result: list[dict[str, Any]] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        result.append({"day": day, "bytes": totals.get(day, 0)})
    return result
