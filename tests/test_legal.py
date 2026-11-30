"""Правовые документы и окно согласия с ними."""

from __future__ import annotations

from fastapi.testclient import TestClient


def csrf(client: TestClient) -> str:
    client.get("/terms")
    return client.cookies.get("vpn_csrf") or ""


def test_terms_page(client: TestClient) -> None:
    page = client.get("/terms")

    assert page.status_code == 200
    assert "Лицензионное соглашение" in page.text
    assert "Гражданского кодекса Российской Федерации" in page.text
    # В документе тематика сервиса не упоминается.
    assert "VPN" not in page.text


def test_cookies_page(client: TestClient) -> None:
    page = client.get("/cookies")

    assert page.status_code == 200
    assert "Соглашение об использовании cookie" in page.text
    assert "152-ФЗ" in page.text
    assert "VPN" not in page.text


def test_consent_banner_is_shown(client: TestClient) -> None:
    page = client.get("/login")

    assert "/accept-terms" in page.text
    assert "Принять" in page.text
    assert "consent-overlay" in page.text


def test_documents_show_bar_instead_of_modal(client: TestClient) -> None:
    """На страницах документов окно не перекрывает текст."""

    for path in ("/terms", "/cookies"):
        page = client.get(path)

        assert "consent-bar" in page.text
        assert "consent-overlay" not in page.text
        assert "/accept-terms" in page.text


def test_accept_terms_from_document_page(client: TestClient) -> None:
    response = client.post(
        "/accept-terms",
        data={"csrf": csrf(client), "next": "/cookies"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/cookies"
    assert "consent-bar" not in client.get("/cookies").text


def test_accept_terms_hides_banner(client: TestClient) -> None:
    response = client.post(
        "/accept-terms",
        data={"csrf": csrf(client), "next": "/login"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert client.cookies.get("vpn_terms") == "1"
    assert "Принять" not in client.get("/login").text


def test_accept_terms_requires_csrf(client: TestClient) -> None:
    response = client.post(
        "/accept-terms",
        data={"next": "/login"},
        follow_redirects=False,
    )

    assert response.status_code == 403


def test_accept_terms_ignores_external_next(client: TestClient) -> None:
    response = client.post(
        "/accept-terms",
        data={"csrf": csrf(client), "next": "//evil.example"},
        follow_redirects=False,
    )

    assert response.headers["location"] == "/login"
