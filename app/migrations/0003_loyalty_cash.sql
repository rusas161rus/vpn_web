-- 0003_loyalty_cash.sql — реферальная скидка и касса.
--
-- Лояльность: скидка = (приглашённые × percent_per_referral), но не больше 100%.
-- Процент за человека и базовая цена настраиваются в админке (одна строка).
--
-- Касса: каждая операция — доход или расход. Остаток считается как
-- сумма доходов минус сумма расходов, отдельной таблицы баланса нет.
--
-- Хостинги: цена за месяц, дата «оплачен до» и отметка об оплате, которая
-- создаёт расход в кассе и сдвигает дату на месяц.

CREATE TABLE loyalty_settings (
    singleton           boolean PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    percent_per_referral integer NOT NULL DEFAULT 10
                        CHECK (percent_per_referral BETWEEN 1 AND 100),
    base_price          numeric(12, 2) NOT NULL DEFAULT 1500
                        CHECK (base_price >= 0),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    updated_by          bigint
);

INSERT INTO loyalty_settings (singleton) VALUES (TRUE);

-- Кого пригласили. Приглашённый может быть без Telegram: тогда только имя.
CREATE TABLE referrals (
    id                   bigserial PRIMARY KEY,
    referrer_telegram_id bigint NOT NULL,
    invited_telegram_id  bigint,
    invited_name         text,
    created_at           timestamptz NOT NULL DEFAULT now(),
    created_by           bigint
);

CREATE INDEX referrals_referrer_idx ON referrals (referrer_telegram_id);

CREATE TABLE cash_transactions (
    id          bigserial PRIMARY KEY,
    kind        text NOT NULL CHECK (kind IN ('income', 'expense')),
    occurred_on date NOT NULL,
    amount      numeric(12, 2) NOT NULL CHECK (amount > 0),
    category    text,
    source      text,
    note        text,
    created_by  bigint,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX cash_transactions_date_idx ON cash_transactions (occurred_on DESC);

CREATE TABLE hostings (
    id          bigserial PRIMARY KEY,
    name        text NOT NULL,
    location    text,
    price_month numeric(12, 2) NOT NULL CHECK (price_month >= 0),
    paid_until  date,
    active      boolean NOT NULL DEFAULT TRUE,
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
