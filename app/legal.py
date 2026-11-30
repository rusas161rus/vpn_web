"""Правовые документы: версия соглашения и факт его принятия.

Тексты лежат в шаблонах `legal_terms.html` и `legal_cookies.html`.
Здесь — только версия: когда условия меняются, версию надо поднять,
и баннер согласия покажется пользователям снова.
"""

from __future__ import annotations

from fastapi import Request

# Cookie «соглашение принято». HttpOnly: значение читает сервер.
TERMS_COOKIE = "vpn_terms"
TERMS_VERSION = "1"
TERMS_MAX_AGE = 365 * 24 * 3600

# Дата редакции документов — её видно на страницах.
TERMS_UPDATED = "1 декабря 2026 г."


def accepted(request: Request) -> bool:
    """Принял ли пользователь текущую редакцию документов."""

    return request.cookies.get(TERMS_COOKIE) == TERMS_VERSION
