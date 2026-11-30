-- 0006_credentials.sql — вход в кабинет без Telegram.
--
-- Логин и пароль привязываются к telegram_id: это тот же человек, просто
-- второй способ войти, если Telegram недоступен. Пароль хранится только
-- как scrypt-хеш с индивидуальной солью, открытый текст не сохраняется.
--
-- Логин приводится к нижнему регистру в коде, поэтому UNIQUE здесь
-- сравнивает уже нормализованные значения.

CREATE TABLE web_credentials (
    telegram_id   bigint PRIMARY KEY REFERENCES users (telegram_id) ON DELETE CASCADE,
    login         text NOT NULL UNIQUE,
    password_hash text NOT NULL,
    password_salt text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
