"""Версия сборки.

CI передаёт сюда git-коммит при сборке образа. По `/version` видно,
какой код реально запущен, — это снимает вопросы «обновилось или нет».
"""

from __future__ import annotations

import os

REVISION = os.getenv("GIT_REVISION", "dev")
