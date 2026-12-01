"""Настройки веб-приложения: единственное место, где читается `.env`.

Правило то же, что в боте: поле без значения по умолчанию обязательно —
без него приложение не стартует. Пустое значение необязательного поля
означает «функция выключена».
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Корень репозитория: рядом app/ лежит .env (в контейнере — /app/.env).
BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"


class Settings(BaseSettings):
    """Все настройки приложения в одном объекте."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Общее ---
    app_name: str = "VPN Кабинет"
    log_level: str = "INFO"
    # Публичный адрес кабинета: нужен для ссылок в письмах и для cookie.
    web_base_url: str = "http://localhost:8000"
    # /docs и /openapi.json по умолчанию закрыты: наружу торчит только UI.
    docs_enabled: bool = False

    # --- HTTP-сервер (uvicorn) ---
    web_host: str = "0.0.0.0"
    web_port: int = 8000

    # --- Сессии (шаг 2) ---
    # 336 часов = 14 дней.
    session_ttl_hours: int = 336
    login_token_ttl_minutes: int = 5
    # Сколько попыток входа в минуту разрешено с одного IP.
    login_rate_limit_per_minute: int = 10
    # false — только для локальной разработки по http.
    cookie_secure: bool = True
    # Часовой пояс интерфейса: в базе UTC, показываем местное время.
    display_timezone: str = "Europe/Moscow"

    # --- PostgreSQL (своя БД кабинета) ---
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "vpn_web"
    db_user: str = "vpn_web"
    db_password: str = Field(min_length=8)
    db_sslmode: str = "require"
    db_min_pool: int = 1
    db_max_pool: int = 10

    # --- Доступ ---
    # Список Telegram ID админов: "111,222". Админка доступна только им.
    admin_telegram_ids: str = ""
    # Username бота без @: из него собирается deep link для входа.
    bot_username: str = ""

    # --- Web API для бота (шаг 3) ---
    # Тот же токен, что WEB_API_TOKEN в .env бота.
    web_api_token: str = ""
    web_api_rate_limit_per_minute: int = 60

    # --- Реквизиты для юридических документов (/terms, /cookies) ---
    legal_entity: str = ""
    legal_inn: str = ""
    legal_address: str = ""
    legal_email: str = ""

    # --- Mini App: проверка подписи initData ---
    # Токен бота нужен только серверу, чтобы проверить, что данные пришли
    # из Telegram, а не подделаны. Клиенту он не отдаётся.
    bot_token: str = ""

    # --- Remnawave, только чтение (шаг 4) ---
    remnawave_base_url: str = ""
    remnawave_api_token: str = ""
    remnawave_verify_tls: bool = True
    remnawave_timeout_seconds: float = 15.0
    remnawave_cache_ttl_seconds: int = 60

    # --- Трафик по дням (панель историю не отдаёт) ---
    # Снимаем usedTrafficBytes раз в 10 минут: чаще — точнее график и
    # быстрее появляются первые данные.
    traffic_sample_interval_seconds: int = 600
    traffic_days: int = 14

    @property
    def admin_ids(self) -> set[int]:
        """ADMIN_TELEGRAM_IDS="111, 222" → {111, 222}."""

        return {
            int(value.strip())
            for value in self.admin_telegram_ids.split(",")
            if value.strip()
        }

    def is_admin(self, telegram_id: int | None) -> bool:
        """Является ли пользователь админом веб-приложения."""

        return telegram_id is not None and telegram_id in self.admin_ids

    @property
    def database_dsn(self) -> str:
        """Строка подключения; пароль экранируется от @ : / ? #."""

        return (
            f"postgresql://{self.db_user}:{quote_plus(self.db_password)}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    def public_summary(self) -> dict[str, object]:
        """Безопасная сводка для логов и диагностики — без токенов и паролей."""

        return {
            "app_name": self.app_name,
            "web_base_url": self.web_base_url,
            "db_host": self.db_host,
            "db_name": self.db_name,
            "admins": len(self.admin_ids),
            "bot_username": self.bot_username or None,
            "remnawave_configured": bool(
                self.remnawave_base_url and self.remnawave_api_token
            ),
        }
