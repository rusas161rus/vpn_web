-- 0008_usage_link.sql — привязка погашенных приглашений к применённой скидке.
--
-- Нужна, чтобы в истории строка «лояльность» показывала, кого именно
-- она учла: до этого связь терялась и приглашённые были видны только
-- отдельными строками.

ALTER TABLE referrals
    ADD COLUMN usage_id bigint REFERENCES loyalty_usages (id) ON DELETE SET NULL;

CREATE INDEX referrals_usage_idx ON referrals (usage_id);
