-- 0001_core.sql — минимальное ядро кабинета.
--
-- Здесь только то, что нужно для входа и для админки:
--   users            — кто заходил в кабинет (ключ — telegram_id);
--   login_sessions   — одноразовые токены входа через deep link в бота;
--   cabinet_sessions — сессии браузера после успешного входа;
--   bot_config       — флаги бота, которые правит админка;
--   bot_heartbeat    — последний пульс бота;
--   admin_audit      — журнал действий администраторов.
--
-- Скидки, касса, хостинги и друзья появятся отдельными миграциями:
-- схема меняется только новым файлом.

CREATE TABLE users (
    telegram_id   bigint PRIMARY KEY,
    username      text,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at  timestamptz NOT NULL DEFAULT now()
);

-- Одноразовый токен входа. В базе только sha256(token): утечка таблицы
-- не даёт возможности войти.
CREATE TABLE login_sessions (
    token_hash  text PRIMARY KEY,
    browser_id  text NOT NULL,
    telegram_id bigint,
    status      text NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'confirmed', 'expired')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);

CREATE INDEX login_sessions_expires_idx ON login_sessions (expires_at);

-- Сессия браузера. token_hash — sha256(cookie), сам cookie в базе не хранится.
CREATE TABLE cabinet_sessions (
    token_hash   text PRIMARY KEY,
    telegram_id  bigint NOT NULL REFERENCES users (telegram_id) ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL
);

CREATE INDEX cabinet_sessions_telegram_idx ON cabinet_sessions (telegram_id);
CREATE INDEX cabinet_sessions_expires_idx ON cabinet_sessions (expires_at);

-- Конфигурация бота: одна строка на всё приложение.
CREATE TABLE bot_config (
    singleton   boolean PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    flags       jsonb NOT NULL DEFAULT '{}'::jsonb,
    maintenance boolean NOT NULL DEFAULT FALSE,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    updated_by  bigint
);

INSERT INTO bot_config (singleton) VALUES (TRUE);

-- Пульс бота: храним последний, история не нужна (её даст Grafana).
CREATE TABLE bot_heartbeat (
    id          bigserial PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now(),
    payload     jsonb NOT NULL
);

CREATE TABLE admin_audit (
    id                bigserial PRIMARY KEY,
    admin_telegram_id bigint NOT NULL,
    action            text NOT NULL,
    payload           jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX admin_audit_created_idx ON admin_audit (created_at DESC);
