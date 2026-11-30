-- 0007_announcement.sql — информационное сообщение админа.
--
-- Одно сообщение на всех пользователей: строка всегда одна (id = 1),
-- поэтому «редактировать» и «удалить» — это upsert и delete.

CREATE TABLE announcement (
    id         integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    body       text NOT NULL,
    created_by bigint,
    updated_at timestamptz NOT NULL DEFAULT now()
);
