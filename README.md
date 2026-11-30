# vpn_web — кабинет VPN-сервиса

Веб-приложение для клиентов VPN и админки: вход через Telegram, подписка,
устройства, трафик, скидки, сервера. Отдельный сервис: своя база, своя
сеть, связь с ботом и Remnawave только по HTTP.

Стек: Python 3.12, FastAPI, Jinja2 + HTMX (без сборки фронтенда), asyncpg,
PostgreSQL 18, Docker Compose. Публикация — через уже развёрнутый
Nginx Proxy Manager (TLS и домен на нём, в compose его нет).

## Что уже есть (шаг 1)

| Файл | Что делает |
|---|---|
| [app/main.py](app/main.py) | Сборка приложения, заголовки безопасности, `/healthz`, запуск uvicorn |
| [app/config.py](app/config.py) | Все настройки из `.env` в одном объекте |
| [app/db.py](app/db.py) | Пул asyncpg, миграции под advisory lock |
| [app/web.py](app/web.py) | Страницы: `/` → `/login`, форма входа |
| [app/templating.py](app/templating.py) | Общий объект Jinja2 |
| [app/logger.py](app/logger.py) | Логи в stdout контейнера |
| [app/healthcheck.py](app/healthcheck.py) | Проба БД для HEALTHCHECK |
| [app/migrations/0001_core.sql](app/migrations/0001_core.sql) | users, login_sessions, cabinet_sessions, bot_config, bot_heartbeat, admin_audit |
| [app/templates/login.html](app/templates/login.html) | Окно авторизации с логотипом |
| [app/static/app.css](app/static/app.css) | Стили (тёмная тема) |
| [app/static/logo.svg](app/static/logo.svg) | Логотип-заглушка, заменяется своим |
| [deploy/docker-compose.yml](deploy/docker-compose.yml) | web + PostgreSQL, порт для Nginx Proxy Manager |
| [deploy/.env.example](deploy/.env.example) | Шаблон настроек сервера |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | lint, типы, тесты, образ в GHCR |

## Локальный запуск

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements-dev.txt
copy deploy\.env.example .env   # заполнить DB_PASSWORD
uvicorn app.main:create_app --factory --reload
```

Приложение поднимется на <http://127.0.0.1:8000>, форма входа — `/login`.
`/docs` выключен по умолчанию: включите `DOCS_ENABLED=true` для разработки.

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
2. **Вход через Telegram** — deep link, `confirm` от бота, cookie-сессия.
3. **Web API для бота** — скидки, флаги, пульс.
4. **Кабинет** — подписка, устройства, трафик по дням, сервера.
5. **Админка** — скидки, касса, хостинги, админы, онлайн-пользователи.
