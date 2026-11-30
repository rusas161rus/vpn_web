-- 0004_traffic.sql — трафик по дням.
--
-- Remnawave отдаёт только накопительный счётчик usedTrafficBytes, истории
-- по дням у него нет. Поэтому раз в час сохраняем значение в traffic_state
-- и пишем прирост в traffic_daily за текущий день (по Москве).
--
-- Уменьшение счётчика означает сброс (перевыпуск подписки или ручной сброс
-- трафика в панели): прирост в этот момент считаем нулевым.

CREATE TABLE traffic_state (
    remnawave_user_id bigint PRIMARY KEY,
    last_used_bytes   bigint NOT NULL,
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE traffic_daily (
    remnawave_user_id bigint NOT NULL,
    day               date NOT NULL,
    bytes             bigint NOT NULL DEFAULT 0 CHECK (bytes >= 0),
    PRIMARY KEY (remnawave_user_id, day)
);

CREATE INDEX traffic_daily_day_idx ON traffic_daily (day);
