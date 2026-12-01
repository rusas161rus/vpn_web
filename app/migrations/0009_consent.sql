-- 0009_consent.sql — согласие с документами из Telegram Mini App.
--
-- Храним в базе, а не в cookie: Mini App может открыться в другом
-- хранилище, а факт согласия нужно подтвердить документально.

CREATE TABLE web_consents (
    telegram_id bigint PRIMARY KEY REFERENCES users (telegram_id) ON DELETE CASCADE,
    version     text        NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT now()
);
