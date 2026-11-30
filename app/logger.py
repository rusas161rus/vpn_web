"""Настройка логирования приложения."""

from __future__ import annotations

import logging


def setup_logging(level: str) -> None:
    """Единый формат логов в stdout контейнера."""

    logging.basicConfig(
        level=level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # access-лог uvicorn и httpx на INFO дают слишком много шума.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
