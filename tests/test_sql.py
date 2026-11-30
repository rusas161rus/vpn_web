"""Синтаксис SQL проверяется парсером PostgreSQL, без запуска сервера БД.

Зачем: тесты на заглушке не выполняют SQL, поэтому опечатка в запросе
(например, псевдоним `user` — зарезервированное слово) всплывает только
на сервере. pglast — это настоящий парсер PostgreSQL в Python.

Проверяются все модули `app/`: SQL живёт не только в db.py.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from pglast import parse_sql
from pglast.parser import ParseError

APP_DIR = Path(__file__).resolve().parent.parent / "app"
MODULES = sorted(APP_DIR.glob("*.py"))
SQL_START = re.compile(r"^\s*(SELECT|WITH|INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


def sql_statements(path: Path) -> list[str]:
    """Строковые литералы модуля, которые начинаются как SQL-запрос.

    Докстринги пропускаем: они тоже могут начинаться со слова SELECT
    («SELECT, который возвращает несколько строк»), но SQL не являются.
    """

    tree = ast.parse(path.read_text(encoding="utf-8"))

    docstrings: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ):
            docstring = ast.get_docstring(node, clean=False)
            if docstring:
                docstrings.add(docstring)

    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value not in docstrings
        and SQL_START.match(node.value)
    ]


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.name)
def test_module_queries_parse(path: Path) -> None:
    statements = sql_statements(path)
    if not statements:
        pytest.skip("в модуле нет SQL")

    for sql in statements:
        try:
            parse_sql(sql)
        except ParseError as exc:
            pytest.fail(f"{path.name}: {exc}\n\n{sql}")


def test_sql_is_found_in_expected_modules() -> None:
    """Если SQL перестанет находиться, тест выше станет пустым и бесполезным."""

    for name in ("db.py", "discounts.py", "botconfig.py", "audit.py", "admin.py"):
        assert sql_statements(APP_DIR / name), f"в {name} не найдено SQL"


@pytest.mark.parametrize(
    "migration",
    sorted((APP_DIR / "migrations").glob("*.sql")),
    ids=lambda path: path.name,
)
def test_migrations_parse(migration: Path) -> None:
    try:
        parse_sql(migration.read_text(encoding="utf-8"))
    except ParseError as exc:
        pytest.fail(f"{migration.name}: {exc}")


def test_parser_rejects_reserved_alias() -> None:
    """Самопроверка: `user` как псевдоним таблицы — синтаксическая ошибка."""

    with pytest.raises(ParseError):
        parse_sql("SELECT user.telegram_id FROM users AS user")
