# vpn_web — кабинет VPN-сервиса

Веб-приложение для клиентов VPN и админки: вход через Telegram, скидки,
подписка, устройства, трафик, сервера. Отдельный сервис: своя база, своя
сеть, связь с ботом и Remnawave только по HTTP.

Стек: Python 3.12, FastAPI, Jinja2 + HTMX (без сборки фронтенда), asyncpg,
PostgreSQL 18, Docker Compose. Публикация — через уже развёрнутый
Nginx Proxy Manager (TLS и домен на нём, в compose его нет).

## Что уже есть

| Файл | Что делает |
|---|---|
| [app/main.py](app/main.py) | Сборка приложения, заголовки безопасности, CSRF, `/healthz` |
| [app/config.py](app/config.py) | Все настройки из `.env` в одном объекте |
| [app/db.py](app/db.py) | Пул asyncpg, миграции под advisory lock, сессии |
| [app/auth.py](app/auth.py) | Вход: `start`, `status`, `confirm`, cookie-сессия |
| [app/credentials.py](app/credentials.py) | Логин и пароль (scrypt) как второй способ входа |
| [app/api.py](app/api.py) | Формат ошибок API и проверка Bearer-токена бота |
| [app/security.py](app/security.py) | Токены, sha256, имя cookie CSRF |
| [app/ratelimit.py](app/ratelimit.py) | Ограничитель попыток входа |
| [app/discounts.py](app/discounts.py) | Действующая скидка: ручная или реферальная (берём большую) |
| [app/loyalty.py](app/loyalty.py) | Приглашённые, процент за человека, итоговая цена |
| [app/cash.py](app/cash.py) | Касса: доходы/расходы, остаток, хостинги и оплата |
| [app/audit.py](app/audit.py) | Журнал действий администраторов |
| [app/announcement.py](app/announcement.py) | Информационное сообщение админа для кабинета |
| [app/remnawave.py](app/remnawave.py) | Read-only клиент панели: подписки, устройства, ноды |
| [app/traffic.py](app/traffic.py) | Трафик по дням: история панели, запасной вариант — свои снимки |
| [app/cache.py](app/cache.py) | TTL-кэш ответов панели (60 секунд) |
| [app/botconfig.py](app/botconfig.py) | Флаги бота и последний пульс |
| [app/botapi.py](app/botapi.py) | `/api/v1/discounts`, `/bot/config`, `/bot/heartbeat` |
| [app/admin.py](app/admin.py) | Админка: скидки и лояльность одной страницей, флаги, пульс, журнал |
| [app/admin_cash.py](app/admin_cash.py) | Касса: операции, хостинги, оплата на 1–12 месяцев, правка |
| [app/web.py](app/web.py) | Страницы: `/login`, `/cabinet`, `/logout` |
| [app/formatting.py](app/formatting.py) | UTC ↔ местное время, ISO 8601 |
| [app/templating.py](app/templating.py) | Общий рендер Jinja2 (CSRF, название, год) |
| [app/logger.py](app/logger.py) | Логи в stdout контейнера |
| [app/healthcheck.py](app/healthcheck.py) | Проба БД для HEALTHCHECK |
| [app/migrations/0001_core.sql](app/migrations/0001_core.sql) | users, login_sessions, cabinet_sessions, bot_config, bot_heartbeat, admin_audit |
| [app/migrations/0002_discounts.sql](app/migrations/0002_discounts.sql) | discounts |
| [app/migrations/0003_loyalty_cash.sql](app/migrations/0003_loyalty_cash.sql) | referrals, loyalty_settings, cash_transactions, hostings |
| [app/migrations/0004_traffic.sql](app/migrations/0004_traffic.sql) | traffic_state, traffic_daily |
| [app/migrations/0005_loyalty_usage.sql](app/migrations/0005_loyalty_usage.sql) | loyalty_usages, redeemed_at |
| [app/migrations/0006_credentials.sql](app/migrations/0006_credentials.sql) | web_credentials (логин и пароль) |
| [app/migrations/0007_announcement.sql](app/migrations/0007_announcement.sql) | announcement (сообщение для кабинета) |
| [app/templates/login.html](app/templates/login.html) | Окно авторизации с логотипом |
| [app/templates/cabinet.html](app/templates/cabinet.html) | Кабинет: скидка, история, сессия |
| [app/templates/admin_dashboard.html](app/templates/admin_dashboard.html) | Сводка, флаги бота, пульс, журнал |
| [app/templates/admin_discounts.html](app/templates/admin_discounts.html) | Выдача скидок и таблица |
| [app/static/login.js](app/static/login.js) | Deep link в новой вкладке, ожидание статуса |
| [deploy/docker-compose.yml](deploy/docker-compose.yml) | web + PostgreSQL, порт для Nginx Proxy Manager |
| [deploy/.env.example](deploy/.env.example) | Шаблон настроек сервера |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | lint, типы, тесты, образ в GHCR |

## Web API для бота

Все ручки закрыты `Authorization: Bearer <WEB_API_TOKEN>` (пустой токен —
`503`, неверный — `401`).

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/v1/discounts/by-telegram/{id}` | максимальная действующая скидка |
| GET | `/api/v1/bot/config` | флаги `reissue`, `device_monitor`, `maintenance` |
| POST | `/api/v1/bot/heartbeat` | пульс бота (204) |

Скидка действует, пока `used_at IS NULL` и не истёк `expires_at`. Админ
отмечает использование вручную — после этого бот скидку не видит.
Флаги бот опрашивает раз в минуту (при ошибке работает со старыми
значениями), пульс отправляет раз в 5 минут.

## Вход по логину и паролю

Логин и пароль задаются в кабинете (раздел «Вход без Telegram») после
входа через бота — это второй способ на случай, если Telegram недоступен.

- логин: 3–32 символа, латиница, цифры, `.`, `-`, `_`; хранится в нижнем регистре;
- пароль: scrypt с индивидуальной солью (~16 МБ памяти), открытый текст не сохраняется;
- попытки входа ограничены: 10 в минуту на IP и логин;
- учётная запись привязана к `telegram_id`: подписка, скидки и история — те же;
- удалить вход по паролю можно там же в кабинете.

## Кабинет и админка

`/admin` доступна только Telegram ID из `ADMIN_TELEGRAM_IDS`; отдельного
пароля нет — вход тот же, через бота. Разделы: сводка и флаги бота,
`/admin/discounts` — все скидки (параметры лояльности, процент за
приглашённого, ручные скидки, приглашённые, сводка и общая история),
`/admin/cash` — касса и хостинги. Формы защищены CSRF-токеном (двойная
отправка: cookie + скрытое поле), все действия пишутся в `admin_audit`.

Две программы скидок не складываются: клиенту достаётся большая из
ручной и реферальной. Иначе 15% из админки и 80% за друзей превратились
бы в 95%, чего никто не планировал.

## Локальный запуск

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements-dev.txt
copy deploy\.env.example .env   # заполнить DB_PASSWORD, BOT_USERNAME, ADMIN_TELEGRAM_IDS
uvicorn app.main:create_app --factory --reload
```

Приложение поднимется на <http://127.0.0.1:8000>, форма входа — `/login`.
Без `BOT_USERNAME` кнопка входа выключена. Для локальной проверки по http
поставьте `COOKIE_SECURE=false`, иначе браузер не сохранит cookie сессии.
`/docs` выключен по умолчанию (`DOCS_ENABLED=true`).

Проверки перед коммитом:

```bash
ruff check app tests
ruff format --check app tests
mypy app
pytest -q
```

SQL проверяется парсером PostgreSQL (`pglast`) — см. `tests/test_sql.py`:
это ловит ошибки вроде зарезервированного слова `user` без запуска базы.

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
   Плюс вход по логину и паролю (scrypt) — если Telegram недоступен. *Готово.*
3. **Web API для бота** — скидки, флаги, пульс, админка. *Готово* (веб и бот).
4. **Кабинет** — подписка со ссылкой, устройства, сервера, трафик по дням. *Готово.*
5. **Админка** — касса, хостинги, админы, онлайн-пользователи, мониторинг.

