"""Общий объект Jinja2: шаблоны лежат рядом с кодом, в app/templates.

Импортируется страницами (`app.web`) и админкой (`app.admin`), поэтому
живёт отдельным модулем — иначе получился бы цикл импортов.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
