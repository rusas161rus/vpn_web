# Развёртывание кабинета на сервере B

На сервере нужны только `docker-compose.yml` + `.env`: код приезжает
в образе из GHCR. TLS, домен и сертификаты — на **Nginx Proxy Manager**,
который уже развёрнут и в этот compose не входит.

Данные — в именованном томе Docker, поэтому каталог, из которого
запускается compose, ни на что не влияет.

## 1. Подготовка

```bash
docker --version && docker compose version   # нужен compose v2
mkdir -p /opt/vpn_web && cd /opt/vpn_web
# скопировать сюда docker-compose.yml и .env.example
cp .env.example .env
```

Заполнить `.env`:

```bash
# пароль БД
openssl rand -hex 24
# токен для бота (этот же — в .env бота как WEB_API_TOKEN)
openssl rand -hex 32
```

Минимум для старта: `DB_PASSWORD`, `WEB_BASE_URL`, `PUBLISH_PORT`.
`WEB_API_TOKEN`, `ADMIN_TELEGRAM_IDS`, `BOT_USERNAME` понадобятся на шагах 2–3.
`WEB_BASE_URL` — адрес, который вы создадите в NPM (`https://cabinet.example.com`).

## 2. Первый запуск

```bash
docker compose up -d --build
docker compose logs -f web
```

Сборка из исходников нужна, пока в GHCR нет образа. Дальше — только образ.

Проверка на самом сервере (без NPM, пока домен не подключён):

```bash
curl -sS http://127.0.0.1:8000/healthz     # {"status":"ok","database":"ok"}
curl -sS -I http://127.0.0.1:8000/login   # 200, CSP и X-Frame-Options
```

## 3. Nginx Proxy Manager

В панели NPM: **Hosts → Proxy Hosts → Add Proxy Host**.

| Поле | Значение |
|---|---|
| Domain Names | `cabinet.example.com` (ваш поддомен) |
| Scheme | `http` |
| Forward Hostname / IP | IP сервера, либо `host.docker.internal` (если NPM в докере с `host-gateway`) |
| Forward Port | `8000` (`PUBLISH_PORT`) |
| Websockets Support | включить (пригодится для HTMX/SSE) |
| Block Common Exploits | включить |

Вкладка **SSL**: `Request a new SSL Certificate`, `Force SSL`, `HTTP/2`,
`HSTS Enabled`, согласиться с условиями.

Что не нужно настраивать в NPM:

- заголовки безопасности (`CSP`, `X-Frame-Options`) уже отдаёт приложение —
  дублировать их в NPM не стоит, иначе легко получить конфликт CSP;
- проксирование `/static` отдельно: статику отдаёт само приложение.

Порт `8000` не должен быть доступен из интернета напрямую. Если на сервере
работает `ufw`:

```bash
sudo ufw deny 8000/tcp
# NPM в докере ходит с адресов docker-сети:
sudo ufw allow from 172.16.0.0/12 to any port 8000 proto tcp
```

Проверка после включения NPM:

```bash
curl -sS https://cabinet.example.com/healthz
```

## 4. Обновление

```bash
cd /opt/vpn_web
docker compose pull
docker compose up -d
docker compose logs --tail=50 web
```

Миграции применяются самим приложением при старте под advisory lock.

## 5. Данные и бэкап

| Том | Что внутри |
|---|---|
| `vpn-web-pgdata` | база кабинета |

Бэкап:

```bash
docker compose exec db pg_dump -U vpn_web -Fc vpn_web > /opt/backups/vpn_web_$(date +%F).dump
```

Восстановление:

```bash
docker compose exec -T db pg_restore -U vpn_web --clean --if-exists -d vpn_web < backup.dump
```

## 6. Частые проблемы

| Симптом | Причина и что делать |
|---|---|
| `pull access denied` | образа в GHCR ещё нет: соберите `docker compose up -d --build` или дождитесь CI |
| `DB_PASSWORD` обязателен | в `.env` пустой пароль — заполните |
| `/healthz` вернул 503 | база недоступна: `docker compose logs db` |
| NPM отдаёт 502 | проверьте `PUBLISH_PORT`, IP/hostname в NPM и что контейнер healthy |
| NPM отдаёт 502 после перезапуска | `docker compose ps` — контейнер `vpn-web` должен быть `healthy` |
| Форма входа без стилей | порт смотрит не туда или `/static` не отдаётся: `docker compose logs web` |
| Приложение падает на старте | `docker compose logs web` — обычно неверный `.env` или нет БД |

## 7. Полезное

```bash
docker compose ps
docker compose logs --tail=100 web
docker compose exec web python -m app.healthcheck
docker volume inspect vpn-web-pgdata
docker network ls    # если NPM и кабинет нужно свести в одну сеть
```

## 8. Вход в кабинет: что прописать в боте

Веб и бот должны знать друг друга. На сервере B (кабинет) в `.env`:

```dotenv
BOT_USERNAME=my_vpn_bot          # без @
WEB_API_TOKEN=<случайные 32 байта>
```

На сервере A (бот) в `.env` — те же токен и адрес кабинета:

```dotenv
WEB_API_URL=https://cabinet.example.com
WEB_API_TOKEN=<тот же токен>
```

Затем `docker compose pull && docker compose up -d` в обоих проектах.

Проверка:

```bash
curl -sS -X POST https://cabinet.example.com/api/v1/auth/telegram/start
# {"token": "...", "deep_link": "https://t.me/my_vpn_bot?start=web_...", ...}

# имитация подтверждения ботом
curl -sS -o /dev/null -w '%{http_code}\n' -X POST \
  -H "Authorization: Bearer $WEB_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"token":"<token>","telegram_id":123456789,"username":"test"}' \
  https://cabinet.example.com/api/v1/auth/telegram/confirm
# 204
```

После этого кнопка «Войти через Telegram» на `/login` ведёт в бота,
а кабинет открывается по cookie сессии.

Без `BOT_USERNAME` кнопка выключена, а `/auth/telegram/start` отвечает
`503 login_disabled`; без `WEB_API_TOKEN` бот получает `503` на `confirm`.

## 9. Админка

Доступ только у Telegram ID из `ADMIN_TELEGRAM_IDS` (через запятую, без @).
Свой ID можно узнать в боте: кнопка «Мой Telegram ID» или команда `/id`.

```dotenv
ADMIN_TELEGRAM_IDS=123456789,987654321
```

После обновления у этого пользователя в шапке кабинета появится ссылка
«Админка» (`/admin`). Внутри:

- флаги бота: перевыпуск подписки, монитор устройств, режим обслуживания;
- последний пульс бота (версия, подписки, ноды);
- скидки: выдать, погасить, удалить, фильтр по Telegram ID;
- журнал действий администраторов.

Скидка одноразовая: пока её не отметили использованной, бот её покажет.
Флаги бот забирает раз в минуту, пульс присылает раз в 5 минут — для
этого бот должен быть обновлён до той же версии, что и кабинет.
