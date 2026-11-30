# Образ веб-приложения. Контекст сборки — корень репозитория:
#   docker build -t vpn-web .
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# tzdata нужен, чтобы TZ из .env влиял на время в логах и на МСК в интерфейсе.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# Зависимости отдельным слоем: правки кода не пересобирают их заново.
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Только код приложения: тесты и deploy в образе не нужны.
COPY app ./app

# Коммит сборки: CI передаёт его сюда, /version показывает запущенный код.
ARG GIT_REVISION=dev
ENV GIT_REVISION=$GIT_REVISION

# Непривилегированный пользователь: контейнеру нечего делать от root.
RUN useradd --system --uid 10001 --no-create-home appuser
USER appuser

EXPOSE 8000

# Проверка живости: подключение к PostgreSQL (см. healthcheck в compose).
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python", "-m", "app.healthcheck"]

# Приложение само читает .env/переменные окружения и поднимает uvicorn.
CMD ["python", "-m", "app.main"]
