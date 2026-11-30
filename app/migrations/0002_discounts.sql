-- 0002_discounts.sql — персональные скидки.
--
-- Скидка одноразовая: пока used_at IS NULL, её видят бот и кабинет.
-- Отметку об использовании ставит админ, когда клиент оплатил продление
-- со скидкой. После этого скидка остаётся в истории, но не предлагается.
--
-- telegram_id без внешнего ключа: скидку можно выдать и тому, кто ещё
-- ни разу не заходил в кабинет (пользователи живут в Remnawave и боте).

CREATE TABLE discounts (
    id          bigserial PRIMARY KEY,
    telegram_id bigint NOT NULL,
    percent     integer NOT NULL CHECK (percent BETWEEN 1 AND 100),
    source      text NOT NULL DEFAULT 'manual'
                CHECK (source IN ('manual', 'loyalty', 'promo')),
    reason      text,
    expires_at  timestamptz,
    created_by  bigint,
    created_at  timestamptz NOT NULL DEFAULT now(),
    used_at     timestamptz,
    used_by     bigint
);

CREATE INDEX discounts_telegram_idx ON discounts (telegram_id);

-- Частичный индекс: бот и кабинет всегда ищут только непогашенные скидки.
CREATE INDEX discounts_active_idx
    ON discounts (telegram_id)
    WHERE used_at IS NULL;
