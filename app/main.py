"""Точка входа: FastAPI-приложение, проверка живости и запуск uvicorn.

Модуль намеренно не создаёт приложение на импорте: настройки читаются
только когда приложение действительно поднимается. Так тесты могут
собрать `create_app()` со своими настройками, не читая `.env`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app import traffic
from app.admin import router as admin_router
from app.admin_cash import router as admin_cash_router
from app.auth import router as auth_router
from app.botapi import router as botapi_router
from app.config import Settings
from app.db import Database
from app.logger import setup_logging
from app.remnawave import RemnawaveClient
from app.security import CSRF_COOKIE, new_token
from app.web import router as web_router

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

# CSRF-токен живёт месяц: он не даёт доступа, только защищает формы.
CSRF_COOKIE_MAX_AGE = 30 * 24 * 3600

# Заголовки безопасности: один раз на всё приложение, в том числе на 404.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}

# Mini App открывается внутри Telegram (в том числе в iframe на
# web.telegram.org), поэтому для /app разрешаем его скрипт и встраивание.
MINI_APP_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; "
    "script-src 'self' https://telegram.org; base-uri 'none'; "
    "form-action 'self'; frame-ancestors https://web.telegram.org "
    "https://telegram.org https://*.telegram.org"
)


def _security_headers(path: str) -> dict[str, str]:
    """Заголовки для конкретного пути: у Mini App свои послабления."""

    if path.rstrip("/") == "/app":
        headers = dict(SECURITY_HEADERS)
        headers["Content-Security-Policy"] = MINI_APP_CSP
        # X-Frame-Options запретил бы встраивание в Telegram Web.
        headers.pop("X-Frame-Options", None)
        return headers
    return SECURITY_HEADERS


async def security_headers(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Добавить заголовки безопасности ко всем ответам."""

    response = await call_next(request)
    for name, value in _security_headers(request.url.path).items():
        response.headers.setdefault(name, value)
    # API-ответы содержат токены; HTML-страницы — данные пользователя.
    # Их нельзя кэшировать ни браузеру, ни прокси: иначе кабинет может
    # открыться без входа из чужого кэша. Статику кэшируем, но с проверкой.
    if request.url.path.startswith("/api/v1"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    else:
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Vary", "Cookie")
    return response


async def csrf_token(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Выдать CSRF-токен до отрисовки страницы.

    Токен лежит в HttpOnly-cookie и дублируется скрытым полем формы;
    при POST значения должны совпасть (двойная отправка).
    """

    token = request.cookies.get(CSRF_COOKIE) or ""
    fresh = len(token) != 32
    if fresh:
        token = new_token()

    request.state.csrf = token
    response = await call_next(request)

    if fresh:
        response.set_cookie(
            CSRF_COOKIE,
            token,
            max_age=CSRF_COOKIE_MAX_AGE,
            httponly=True,
            secure=request.app.state.settings.cookie_secure,
            samesite="lax",
            path="/",
        )
    return response


async def traffic_loop(
    db: Database,
    panel: RemnawaveClient,
    settings: Settings,
) -> None:
    """Снимать счётчик трафика: первый раз — базовая линия, дальше прирост.

    Панель не отдаёт историю, поэтому без этих замеров график будет пустым.
    Первый проход не пишет прирост: за время простоя контейнера он неизвестен.
    """

    await asyncio.sleep(10)
    first = True

    while True:
        try:
            result = await traffic.sample(
                db,
                panel,
                baseline=first,
            )
            if first:
                logger.info(
                    "Трафик: базовая линия записана для %s подписок",
                    result["subscriptions"],
                )
            elif result["updated"]:
                logger.info("Трафик: обновлено подписок %s", result["updated"])
            first = False
        except Exception:
            # Ошибку не считаем фатальной: следующий замер повторит попытку.
            logger.exception("Снимок трафика не удался")

        await asyncio.sleep(settings.traffic_sample_interval_seconds)


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    remnawave: RemnawaveClient | None = None,
) -> FastAPI:
    """Собрать приложение: настройки, БД, панель, статика, страницы.

    `database` и `remnawave` нужны тестам: подменяем заглушками и не ходим
    ни в PostgreSQL, ни в Remnawave.
    """

    settings = settings or Settings()  # type: ignore[call-arg]
    setup_logging(settings.log_level)
    db = database or Database(settings)
    panel = remnawave or RemnawaveClient(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await db.start()
        logger.info("Приложение запущено: %s", settings.web_base_url)

        sampler: asyncio.Task[None] | None = None
        if panel.enabled:
            sampler = asyncio.create_task(traffic_loop(db, panel, settings))

        try:
            yield
        finally:
            if sampler is not None:
                sampler.cancel()
                with suppress(asyncio.CancelledError):
                    await sampler
            await panel.close()
            await db.close()

    app = FastAPI(
        title=settings.app_name,
        lifespan=lifespan,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.remnawave = panel

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.middleware("http")(security_headers)
    app.middleware("http")(csrf_token)
    app.include_router(web_router)
    app.include_router(auth_router)
    app.include_router(botapi_router)
    app.include_router(admin_router)
    app.include_router(admin_cash_router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        """Живость приложения и доступность БД — для мониторинга и Docker."""

        healthy = await db.ping()
        return JSONResponse(
            {
                "status": "ok" if healthy else "degraded",
                "database": "ok" if healthy else "down",
            },
            status_code=200 if healthy else 503,
        )

    return app


def load_settings() -> Settings:
    """Прочитать настройки и объяснить человеку, чего не хватает в `.env`."""

    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        setup_logging("ERROR")
        for error in exc.errors():
            field = ".".join(str(part) for part in error["loc"]) or "?"
            logger.error("Настройки: %s — %s", field.upper(), error["msg"])
        raise SystemExit(1) from None


def main() -> None:
    """Запуск в контейнере: `python -m app.main`."""

    settings = load_settings()
    logger.info("Старт: %s", settings.public_summary())
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.web_host,
        port=settings.web_port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        server_header=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
