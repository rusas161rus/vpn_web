"""Страницы кабинета: вход, кабинет, выход.

Кабинет читает данные из Remnawave (только чтение) и из своей БД
(скидки, сессии). Если панель не настроена или недоступна, страница
не падает: показывает подсказку.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import announcement, audit, credentials, discounts, loyalty, traffic
from app.auth import COOKIE_SESSION, client_ip, current_user, display_name
from app.formatting import (
    country_flag,
    from_iso,
    human_bytes,
    to_local,
    tolocal_date,
)
from app.legal import TERMS_COOKIE, TERMS_MAX_AGE, TERMS_VERSION
from app.ratelimit import SlidingWindow
from app.remnawave import RemnawaveError
from app.security import csrf_ok, new_token, token_hash
from app.templating import render
from app.version import REVISION

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

# Попытки входа по паролю: в памяти, как и у входа через Telegram.
password_limiter = SlidingWindow()

# Статусы Remnawave → человеческий текст и класс бейджа.
STATUSES = {
    "ACTIVE": ("активна", "active"),
    "EXPIRED": ("истекла", "expired"),
    "DISABLED": ("отключена", "expired"),
    "LIMITED": ("лимит исчерпан", "expired"),
}

# Что делать, если подписка не работает: без этого человек не поймёт,
# что доступ закрыт не у него, а ждёт продления у администратора.
INACTIVE_HINTS = {
    "EXPIRED": "Подписка просрочена — обратитесь к администратору, чтобы продлить.",
    "DISABLED": "Подписка деактивирована — обратитесь к администратору.",
    "LIMITED": "Лимит трафика исчерпан — обратитесь к администратору.",
}

LOGIN_ERRORS = {
    "bad": "Неверный логин или пароль.",
    "limit": "Слишком много попыток входа. Подождите минуту.",
    "csrf": "Форма устарела. Обновите страницу и повторите.",
    "format": "Введите логин и пароль.",
    "no_access": "Ваш Telegram не найден в панели. Обратитесь к администратору.",
}

CREDENTIAL_OK = {
    "credentials": "Логин и пароль сохранены.",
    "credentials_deleted": "Вход по паролю удалён — остался только Telegram.",
}

CREDENTIAL_ERRORS = {
    "login": "Логин: 3–32 символа, латиница, цифры, точка, дефис или подчёркивание.",
    "password": f"Пароль — не короче {credentials.MIN_PASSWORD} символов.",
    "mismatch": "Пароли не совпадают.",
    "taken": "Этот логин уже занят.",
    "csrf": "Форма устарела. Обновите страницу и повторите.",
}


@router.get("/")
async def index() -> RedirectResponse:
    """Корень сайта — сразу форма входа, без промежуточной страницы."""

    return RedirectResponse("/login", status_code=303)


@router.get("/login", response_model=None)
async def login_page(
    request: Request, err: str = ""
) -> HTMLResponse | RedirectResponse:
    """Окно авторизации с логотипом: Telegram или логин с паролем."""

    if await current_user(request) is not None:
        return RedirectResponse("/cabinet", status_code=303)

    settings = request.app.state.settings
    return render(
        request,
        "login.html",
        {
            # Кнопка Telegram активна только когда в .env есть BOT_USERNAME.
            "login_ready": bool(settings.bot_username),
            "error": LOGIN_ERRORS.get(err),
        },
    )


@router.post("/login", response_model=None)
async def password_login(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    login: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
) -> Response:
    """Вход по логину и паролю — на случай, если Telegram недоступен."""

    settings = request.app.state.settings
    if not csrf_ok(request, csrf):
        return RedirectResponse("/login?err=csrf", status_code=303)
    if not login.strip() or not password:
        return RedirectResponse("/login?err=format", status_code=303)

    limit_key = f"pw:{client_ip(request)}:{credentials.normalize_login(login)}"
    if not password_limiter.allow(
        limit_key,
        settings.login_rate_limit_per_minute,
        60,
    ):
        return RedirectResponse("/login?err=limit", status_code=303)

    db = request.app.state.db
    telegram_id = await credentials.authenticate(db, login, password)
    if telegram_id is None:
        logger.warning("Вход по паролю: отказ (ip=%s)", client_ip(request))
        return RedirectResponse("/login?err=bad", status_code=303)

    # Пароль верный, но в панели человека уже нет: вход закрыт.
    if await _panel_has_user(request, telegram_id) is False:
        logger.warning("Вход по паролю: нет в панели, telegram_id=%s", telegram_id)
        return RedirectResponse("/login?err=no_access", status_code=303)

    session_token = new_token(32)
    await db.create_cabinet_session(
        token_hash(session_token),
        telegram_id,
        settings.session_ttl_hours * 3600,
    )
    logger.info("Вход по паролю: telegram_id=%s", telegram_id)

    response = RedirectResponse("/cabinet", status_code=303)
    response.set_cookie(
        COOKIE_SESSION,
        session_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.get("/cabinet", response_model=None)
async def cabinet_page(
    request: Request,
    ok: str = "",
    err: str = "",
    fresh: int = 0,
) -> HTMLResponse | RedirectResponse:
    """Личный кабинет: подписка, устройства, сервера, скидки, вход без Telegram."""

    settings = request.app.state.settings
    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    telegram_id = int(user["telegram_id"])
    timezone = settings.display_timezone
    db = request.app.state.db
    panel = request.app.state.remnawave

    # «Проверить снова»: статус в панели поменяли только что — кэш не ждём.
    if fresh:
        panel.forget_user(telegram_id)

    subscriptions: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    panel_error = False
    panel_checked = False

    if panel.enabled:
        try:
            nodes = [_node(item) for item in await panel.nodes()]
            found = await panel.users_by_telegram_id(telegram_id)
            panel_checked = True
            for raw in found:
                devices = await panel.devices(int(raw.get("id") or 0))
                subscriptions.append(_subscription(raw, devices, timezone))
        except RemnawaveError as exc:
            logger.warning("Remnawave недоступен: %s", exc)
            panel_error = True

    # Панель ответила, но такого Telegram у неё нет: доступа к кабинету нет.
    # Панель недоступна — не блокируем, иначе авария оставит всех без входа.
    if panel_checked and not subscriptions:
        return await _deny_no_access(request, telegram_id)

    traffic_rows: list[dict[str, Any]] = []
    traffic_total = 0
    traffic_max = 1
    if subscriptions:
        points = await traffic.series_for_users(
            db,
            panel,
            [item["id"] for item in subscriptions],
            settings.traffic_days,
        )
        traffic_rows, traffic_total, traffic_max = _traffic_rows(points)

    active = await discounts.active(db, telegram_id)
    manual_rows = await discounts.history(db, telegram_id)
    usage_rows = await loyalty.usages(db, telegram_id=telegram_id, limit=20)
    login_info = await credentials.get_for_user(db, telegram_id)
    notice = await announcement.load(db)

    history: list[tuple[datetime, dict[str, Any]]] = [
        (row["created_at"], _discount_row(row, timezone)) for row in manual_rows
    ]
    history += [(row["created_at"], _usage_row(row, timezone)) for row in usage_rows]
    history.sort(key=lambda item: item[0], reverse=True)

    # Кого пригласил: id, имя от админа и название подписки из панели.
    invited: list[dict[str, Any]] = []
    for row in await loyalty.referrals_for(db, telegram_id):
        invited_tg = row["invited_telegram_id"]
        subscription = ""
        if invited_tg is not None and panel.enabled:
            try:
                found = await panel.users_by_telegram_id(int(invited_tg))
            except RemnawaveError as exc:
                logger.warning("Remnawave: подписка приглашённого недоступна: %s", exc)
                found = []
            if found:
                subscription = str(found[0].get("username") or "")

        invited.append(
            {
                "telegram_id": invited_tg if invited_tg is not None else "—",
                "name": row["invited_name"] or "—",
                "subscription": subscription or "—",
                "added_at": to_local(row["created_at"], timezone),
            }
        )

    return render(
        request,
        "cabinet.html",
        {
            "active_nav": "cabinet",
            "display_name": display_name(user),
            "telegram_id": telegram_id,
            "first_seen_at": to_local(user["first_seen_at"], timezone),
            "last_seen_at": to_local(user["last_seen_at"], timezone),
            "session_started_at": to_local(user["created_at"], timezone),
            "session_expires_at": to_local(user["expires_at"], timezone),
            "is_admin": settings.is_admin(telegram_id),
            "panel_configured": panel.enabled,
            "panel_error": panel_error,
            "subscriptions": subscriptions,
            "inactive": _inactive_notices(subscriptions),
            "nodes": nodes,
            "traffic_rows": traffic_rows,
            "traffic_max": traffic_max,
            "traffic_total": human_bytes(traffic_total),
            "traffic_days": settings.traffic_days,
            "traffic_empty": traffic_total == 0,
            "discount": _discount_card(active, timezone),
            "discount_history": [item[1] for item in history],
            "invited": invited,
            "credentials": login_info,
            "announcement": notice["body"] if notice else "",
            "flash": CREDENTIAL_OK.get(ok),
            "credential_error": CREDENTIAL_ERRORS.get(err),
        },
    )


@router.post("/cabinet/credentials")
async def save_credentials(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    login: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    password_repeat: Annotated[str, Form()] = "",
) -> Response:
    """Задать логин и пароль для входа без Telegram."""

    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    if not csrf_ok(request, csrf):
        return RedirectResponse("/cabinet?err=csrf", status_code=303)

    telegram_id = int(user["telegram_id"])
    db = request.app.state.db
    login_value = credentials.normalize_login(login)

    if credentials.login_error(login_value):
        return RedirectResponse("/cabinet?err=login", status_code=303)
    if credentials.password_error(password):
        return RedirectResponse("/cabinet?err=password", status_code=303)
    if password != password_repeat:
        return RedirectResponse("/cabinet?err=mismatch", status_code=303)

    existing = await credentials.get_by_login(db, login_value)
    if existing is not None and int(existing["telegram_id"]) != telegram_id:
        return RedirectResponse("/cabinet?err=taken", status_code=303)

    await credentials.set_credentials(
        db,
        telegram_id=telegram_id,
        login=login_value,
        password=password,
    )
    await audit.write(
        db,
        admin_telegram_id=telegram_id,
        action="credentials.set",
        payload={"login": login_value},
    )
    return RedirectResponse("/cabinet?ok=credentials", status_code=303)


@router.post("/cabinet/credentials/delete")
async def delete_credentials(
    request: Request,
    csrf: Annotated[str, Form()] = "",
) -> Response:
    """Отключить вход по паролю (останется только Telegram)."""

    user = await current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)

    if not csrf_ok(request, csrf):
        return RedirectResponse("/cabinet?err=csrf", status_code=303)

    telegram_id = int(user["telegram_id"])
    if await credentials.delete(request.app.state.db, telegram_id):
        await audit.write(
            request.app.state.db,
            admin_telegram_id=telegram_id,
            action="credentials.delete",
        )
    return RedirectResponse("/cabinet?ok=credentials_deleted", status_code=303)


@router.get("/cabinet/nodes.json", response_model=None)
async def cabinet_nodes(request: Request) -> Response:
    """JSON для живого обновления таблицы серверов без перезагрузки страницы.

    Только для своей сессии: список нод общий, но доступ — после входа.
    Кэш панели (60 секунд) не даёт дёргать Remnawave на каждый опрос.
    """

    user = await current_user(request)
    if user is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    telegram_id = int(user["telegram_id"])
    if await _panel_has_user(request, telegram_id) is False:
        return JSONResponse({"error": "no_access"}, status_code=403)

    panel = request.app.state.remnawave
    nodes: list[dict[str, Any]] = []
    if panel.enabled:
        try:
            nodes = [_node(item) for item in await panel.nodes()]
        except RemnawaveError as exc:
            logger.warning("Remnawave недоступен для JSON серверов: %s", exc)

    return JSONResponse(
        {"nodes": nodes},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/cabinet/traffic.json", response_model=None)
async def cabinet_traffic(request: Request) -> Response:
    """JSON для живого графика трафика: страница обновляет его раз в минуту."""

    user = await current_user(request)
    if user is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    settings = request.app.state.settings
    db = request.app.state.db
    panel = request.app.state.remnawave
    telegram_id = int(user["telegram_id"])

    if await _panel_has_user(request, telegram_id) is False:
        return JSONResponse({"error": "no_access"}, status_code=403)

    points: list[dict[str, Any]] = []
    if panel.enabled:
        try:
            subscriptions = await panel.users_by_telegram_id(telegram_id)
        except RemnawaveError as exc:
            logger.warning("Remnawave: подписки недоступны: %s", exc)
            subscriptions = []
        ids = [int(item.get("id") or 0) for item in subscriptions]
        if ids:
            points = await traffic.series_for_users(
                db,
                panel,
                ids,
                settings.traffic_days,
            )

    rows, total, peak = _traffic_rows(points)
    return JSONResponse(
        {"rows": rows, "total": human_bytes(total), "max": peak},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/version", response_model=None)
async def version() -> JSONResponse:
    """Коммит, из которого собран образ: помогает проверять обновления."""

    return JSONResponse(
        {"revision": REVISION},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/app", response_model=None)
async def miniapp_page(request: Request) -> HTMLResponse:
    """Страница Telegram Mini App: вход по initData и переход в кабинет."""

    return render(
        request,
        "miniapp.html",
        {"app_name": "Личный кабинет"},
    )


@router.get("/terms", response_model=None)
async def terms_page(request: Request) -> HTMLResponse:
    """Лицензионное соглашение — публичная страница, без входа."""

    return render(
        request,
        "legal_terms.html",
        {"app_name": "Личный кабинет"},
    )


@router.get("/cookies", response_model=None)
async def cookies_page(request: Request) -> HTMLResponse:
    """Соглашение об использовании cookie и обработке данных."""

    return render(
        request,
        "legal_cookies.html",
        {"app_name": "Личный кабинет"},
    )


@router.post("/accept-terms")
async def accept_terms(
    request: Request,
    csrf: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "",
) -> Response:
    """Принять документы: запоминаем в cookie и возвращаем на страницу."""

    if not csrf_ok(request, csrf):
        return render(
            request,
            "error.html",
            {
                "app_name": "Личный кабинет",
                "message": "Форма устарела. Обновите страницу и повторите.",
            },
            status_code=403,
        )

    # Только свой путь: открытый редирект на чужой сайт не нужен.
    target = next if next.startswith("/") and not next.startswith("//") else "/login"
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        TERMS_COOKIE,
        TERMS_VERSION,
        max_age=TERMS_MAX_AGE,
        httponly=True,
        secure=request.app.state.settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> RedirectResponse:
    """Выйти: удалить сессию в БД и cookie.

    POST, а не GET: SameSite=Lax не отправит cookie в межсайтовом POST,
    поэтому «разлогинить» пользователя чужой страницей не получится.
    """

    token = request.cookies.get(COOKIE_SESSION)
    if token:
        await request.app.state.db.delete_cabinet_session(token_hash(token))

    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_SESSION, path="/")
    return response


def _inactive_notices(subscriptions: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Подписки, которые сейчас не работают: показываем с подсказкой."""

    notices: list[dict[str, str]] = []
    for sub in subscriptions:
        if sub["status_key"] == "active":
            continue
        notices.append(
            {
                "name": sub["name"],
                "status": sub["status"],
                "hint": INACTIVE_HINTS.get(
                    sub["status_code"],
                    "Обратитесь к администратору.",
                ),
            }
        )
    return notices


async def _panel_has_user(request: Request, telegram_id: int) -> bool | None:
    """Есть ли этот Telegram в панели. None — проверить сейчас нельзя."""

    panel = request.app.state.remnawave
    if not panel.enabled:
        return None
    try:
        return bool(await panel.users_by_telegram_id(telegram_id))
    except RemnawaveError as exc:
        logger.warning("Remnawave: проверка доступа не удалась: %s", exc)
        return None


async def _deny_no_access(request: Request, telegram_id: int) -> HTMLResponse:
    """Закрыть кабинет: панель не знает такого Telegram."""

    db = request.app.state.db
    token = request.cookies.get(COOKIE_SESSION)
    if token:
        await db.delete_cabinet_session(token_hash(token))
    logger.warning("Кабинет: доступа нет, telegram_id=%s", telegram_id)

    response = render(
        request,
        "error.html",
        {
            "app_name": "Личный кабинет",
            "title": "Доступ закрыт",
            "message": "Доступ к кабинету закрыт: ваш Telegram не найден в панели. "
            "Обратитесь к администратору.",
            "back_href": "/login",
            "back_text": "Войти заново",
        },
        status_code=403,
    )
    response.delete_cookie(COOKIE_SESSION, path="/")
    return response


def _subscription(
    raw: dict[str, Any],
    devices: list[dict[str, Any]],
    timezone: str,
) -> dict[str, Any]:
    """Подписка Remnawave → данные для карточки."""

    traffic = raw.get("userTraffic") or {}
    used = int(traffic.get("usedTrafficBytes") or 0)
    limit = int(raw.get("trafficLimitBytes") or 0)

    status = str(raw.get("status") or "").upper()
    status_text, status_key = STATUSES.get(
        status, (status.lower() or "неизвестно", "expired")
    )

    return {
        "id": int(raw.get("id") or 0),
        "name": str(raw.get("username") or "без имени"),
        "status": status_text,
        "status_key": status_key,
        "status_code": status or "UNKNOWN",
        "expires": to_local(from_iso(raw.get("expireAt")), timezone),
        "used": human_bytes(used),
        "limit": human_bytes(limit) if limit else "без лимита",
        # Ссылка подписки — секрет: показываем только владельцу, не логируем.
        "url": str(raw.get("subscriptionUrl") or ""),
        # <progress max=100 value=...> — без inline-стилей, CSP не мешает.
        "percent": min(round(used / limit * 100), 100) if limit else 0,
        "has_limit": bool(limit),
        "devices": [_device(item, timezone) for item in devices],
    }


def _device(raw: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Устройство (HWID) → строка списка.

    `updatedAt` — когда устройство последний раз подключалось: по нему
    видно, какое устройство живое, а какое осталось в списке давно.
    """

    platform = " ".join(
        part for part in (raw.get("platform"), raw.get("osVersion")) if part
    )
    return {
        "name": str(raw.get("deviceModel") or platform or "Устройство"),
        "platform": platform or "—",
        "added": to_local(from_iso(raw.get("createdAt")), timezone),
        "updated": to_local(from_iso(raw.get("updatedAt")), timezone),
    }


def _node(raw: dict[str, Any]) -> dict[str, Any]:
    """Нода → строка таблицы серверов: скорость и лимит трафика.

    Пользователю не нужны CPU и память — это администратор смотрит
    в самой панели. В кабинете показываем только то, что его касается:
    скорость канала и сколько трафика на ноде израсходовано.
    """

    stats = (raw.get("system") or {}).get("stats") or {}
    interface = stats.get("interface") or {}
    speed = (
        (
            int(interface.get("rxBytesPerSec") or 0)
            + int(interface.get("txBytesPerSec") or 0)
        )
        * 8
        / 1_000_000
    )

    used = int(raw.get("trafficUsedBytes") or 0)
    limit = int(raw.get("trafficLimitBytes") or 0)
    tracked = bool(raw.get("isTrafficTrackingActive")) and limit > 0

    return {
        "uuid": str(raw.get("uuid") or ""),
        "name": str(raw.get("name") or raw.get("address") or "нода"),
        "flag": country_flag(raw.get("countryCode")),
        "online": bool(raw.get("isConnected")),
        "users": int(raw.get("usersOnline") or 0),
        "speed": f"{speed:.1f} Мбит/с",
        "traffic": (f"{human_bytes(used)} / {human_bytes(limit)}" if tracked else "—"),
        "traffic_percent": min(round(used / limit * 100), 100) if tracked else 0,
        "has_traffic_limit": tracked,
    }


def _discount_card(
    discount: dict[str, Any] | None,
    timezone: str,
) -> dict[str, Any] | None:
    """Действующая скидка для карточки в кабинете."""

    if discount is None:
        return None
    return {
        "percent": discount["percent"],
        "reason": discount["reason"] or "персональная скидка",
        "expires": (
            tolocal_date(discount["expires_at"], timezone)
            if discount["expires_at"]
            else "без срока"
        ),
    }


def _traffic_rows(
    points: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, int]:
    """Точки графика → строки таблицы (сверху сегодня), сумма и максимум."""

    peak = max((point["bytes"] for point in points), default=0)
    rows = [
        {
            "iso": point["day"].isoformat(),
            "date": point["day"].strftime("%d.%m"),
            "bytes": point["bytes"],
            "human": human_bytes(point["bytes"]),
        }
        for point in reversed(points)
    ]
    return rows, sum(point["bytes"] for point in points), peak or 1


def _usage_row(row: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Строка истории: реферальная скидка была применена."""

    created = to_local(row["created_at"], timezone)
    return {
        "percent": row["percent"],
        "created_at": created,
        "expires_at": "—",
        "used_at": created,
        "status": "использована",
    }


def _discount_row(row: dict[str, Any], timezone: str) -> dict[str, Any]:
    """Строка истории скидок в кабинете."""

    used_at = row["used_at"]
    expires_at = row["expires_at"]

    if used_at is not None:
        status = "использована"
    elif expires_at is not None and expires_at <= datetime.now(UTC):
        status = "истекла"
    else:
        status = "действует"

    return {
        "percent": row["percent"],
        "created_at": to_local(row["created_at"], timezone),
        "expires_at": tolocal_date(expires_at, timezone) if expires_at else "бессрочно",
        "used_at": to_local(used_at, timezone) if used_at else "—",
        "status": status,
    }
