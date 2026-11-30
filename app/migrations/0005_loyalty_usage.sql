-- 0005_loyalty_usage.sql — применение накопленной реферальной скидки.
--
-- «Использована» гасит текущие приглашения (redeemed_at) и оставляет
-- строку в loyalty_usages: история сохраняется, а скидка начинает
-- копиться заново со следующего приглашённого.

ALTER TABLE referrals ADD COLUMN redeemed_at timestamptz;
ALTER TABLE referrals ADD COLUMN redeemed_by bigint;

CREATE TABLE loyalty_usages (
    id          bigserial PRIMARY KEY,
    telegram_id bigint NOT NULL,
    percent     integer NOT NULL CHECK (percent BETWEEN 1 AND 100),
    referrals   integer NOT NULL CHECK (referrals > 0),
    created_by  bigint,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX loyalty_usages_telegram_idx ON loyalty_usages (telegram_id);
