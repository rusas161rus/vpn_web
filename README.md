# vpn_web — кабинет VPN-сервиса

Веб-приложение для клиентов VPN и админки: вход через Telegram, подписка,
устройства, трафик, скидки, сервера. Отдельный сервис: своя база, своя
сеть, связь с ботом и Remnawave только по HTTP.

Стек: Python 3.12, FastAPI, Jinja2 + HTMX (без сборки фронтенда), asyncpg,
PostgreSQL 18, Docker Compose. Публикация — через уже развёрнутый
Nginx Proxy Manager (TLS и домен на нём, в compose его нет).

## Что уже есть

| Файл | Что делает |
|---|---|
| [app/main.py](app/main.py) | Сборка приложения, заголовки безопасности, `/healthz`, запуск uvicorn |
| [app/config.py](app/config.py) | Все настройки из `.env` в одном объекте |
| [app/db.py](app/db.py) | Пул asyncpg, миграции под advisory lock, SQL сессий |
| [app/auth.py](app/auth.py) | Вход: `start`, `status`, `confirm`, cookie-сессия |
| [app/api.py](app/api.py) | Формат ошибок API и проверка Bearer-токена бота |
| [app/security.py](app/security.py) | Токены и их sha256 |
| [app/ratelimit.py](app/ratelimit.py) | Ограничитель попыток входа |
| [app/web.py](app/web.py) | Страницы: `/login`, `/cabinet`, `/logout` |
| [app/formatting.py](app/formatting.py) | UTC из БД → местное время |
| [app/templating.py](app/templating.py) | Общий объект Jinja2 |
| [app/logger.py](app/logger.py) | Логи в stdout контейнера |
| [app/healthcheck.py](app/healthcheck.py) | Проба БД для HEALTHCHECK |
| [app/migrations/0001_core.sql](app/migrations/0001_core.sql) | users, login_sessions, cabinet_sessions, bot_config, bot_heartbeat, admin_audit |
| [app/templates/login.html](app/templates/login.html) | Окно авторизации с логотипом |
| [app/templates/cabinet.html](app/templates/cabinet.html) | Кабинет после входа |
| [app/static/login.js](app/static/login.js) | Кнопка входа: deep link и ожидание подтверждения |
| [app/static/app.css](app/static/app.css) | Стили (тёмная тема) |
| [app/static/logo.svg](app/static/logo.svg) | Логотип-заглушка, заменяется своим |
| [deploy/docker-compose.yml](deploy/docker-compose.yml) | web + PostgreSQL, порт для Nginx Proxy Manager |
| [deploy/.env.example](deploy/.env.example) | Шаблон настроек сервера |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | lint, типы, тесты, образ в GHCR |

## Вход через Telegram

```
браузер ──POST /api/v1/auth/telegram/start──► web: token + deep_link
браузер ──открывает https://t.me/<bot>?start=web_<token>
бот      ──POST /api/v1/auth/telegram/confirm (Bearer)──► web: status=confirmed
браузер ──GET /api/v1/auth/telegram/status──► web: cookie сессии + /cabinet
```

- токен одноразовый, живёт 5 минут, в базе только `sha256(token)`;
- токен привязан к cookie браузера (`vpn_browser`), чужой браузер не заберёт сессию;
- `/auth/telegram/start` — не больше 10 запросов в минуту с IP;
- cookie сессии `HttpOnly`, `Secure`, `SameSite=Lax`, срок — `SESSION_TTL_HOURS`;
- токен бота на веб не попадает: бот подтверждает вход своим `WEB_API_TOKEN`.

## Локальный запуск

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements-dev.txt
copy deploy\.env.example .env   # заполнить DB_PASSWORD и BOT_USERNAME
uvicorn app.main:create_app --factory --reload
```

Приложение поднимется на <http://127.0.0.1:8000>, форма входа — `/login`.
Без `BOT_USERNAME` кнопка входа выключена — это подсказка, что вход не настроен.
Для локальной проверки по http поставьте `COOKIE_SECURE=false`, иначе браузер
не сохранит cookie сессии. `/docs` выключен по умолчанию (`DOCS_ENABLED=true`).

Проверки перед коммитом:

```bash
ruff check app tests
ruff format --check app tests
mypy app
pytest -q
```

## Развёртывание

Полный порядок — в [deploy/README.md](deploy/README.md). Коротко:

```bash
cd deploy
cp .env.example .env    # заполнить, сгенерировать пароль и токен
docker compose up -d --build          # пока образа нет в GHCR
docker compose pull && docker compose up -d   # после первого релиза
```

Данные лежат в именованном томе `vpn-web-pgdata`, а `.env` берётся рядом
с compose-файлом, поэтому путь к `docker-compose.yml` на диске ни на что
не влияет.

TLS и домен настраиваются в Nginx Proxy Manager: Proxy Host → схема `http`,
forward на IP сервера (или `host.docker.internal`), порт `8000`. Подробно —
в [deploy/README.md](deploy/README.md).

## План по шагам

1. **Каркас** — приложение, БД, миграции, `/healthz`, форма входа, Docker, CI. *Готово.*
2. **Вход через Telegram** — deep link, `confirm` от бота, cookie-сессия. *Готово* (веб и бот).
3. **Web API для бота** — скидки, флаги, пульс.
4. **Кабинет** — подписка, устройства, трафик по дням, сервера.
5. **Админка** — скидки, касса, хостинги, админы, онлайн-пользователи.
