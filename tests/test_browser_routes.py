import pytest
from fastapi.testclient import TestClient

from kova.config import ensure_token, load_config
from kova.server import create_app
from kova.tools import web
from tests.fake_model import FakeModel, text


@pytest.fixture
def browser_server(tmp_path):
    config = load_config(tmp_path)
    fake = FakeModel([text("Hello there!")])
    app = create_app(config, transport=fake.transport)
    headers = {"Authorization": f"Bearer {ensure_token(config.home)}"}
    with TestClient(app) as client:
        yield client, headers


def test_browser_search_and_open_are_authenticated(browser_server, monkeypatch):
    client, headers = browser_server
    monkeypatch.setattr(web, "search", lambda query: [
        {"title": query, "url": "https://example.com/", "snippet": "A result."},
        {"title": "Bad scheme", "url": "javascript:alert(1)", "snippet": "Must be dropped."},
        {"title": "Bad scheme", "url": "ftp://example.com/", "snippet": "Must be dropped."},
    ])
    monkeypatch.setattr(web, "_fetch", lambda args: "A readable page.")

    search = client.post("/browser/search", headers=headers, json={"query": "Kova"})
    assert search.status_code == 200
    assert search.json()["results"] == [
        {"title": "Kova", "url": "https://example.com/", "snippet": "A result."}
    ]

    opened = client.post("/browser/open", headers=headers, json={"url": "https://example.com/"})
    assert opened.status_code == 200
    assert opened.json() == {
        "url": "https://example.com/",
        "title": "example.com",
        "text": "A readable page.",
    }

    assert client.post("/browser/search", json={"query": "Kova"}).status_code == 401
    assert client.post("/browser/open", json={"url": "https://example.com/"}).status_code == 401


def test_browser_rejects_empty_and_oversized_input(browser_server):
    client, headers = browser_server
    assert client.post("/browser/search", headers=headers, json={"query": "   "}).status_code == 422
    assert client.post("/browser/search", headers=headers, json={"query": "x" * 501}).status_code == 422
    assert client.post("/browser/open", headers=headers, json={"url": "x" * 2049}).status_code == 422
    assert client.post("/browser/open", headers=headers, json={"url": "javascript:alert(1)"}).status_code == 422
    assert client.post("/browser/open", headers=headers, json={"url": "https://user:pass@example.com/"}).status_code == 422
    assert client.post("/browser/open", headers=headers, json={"url": "https://example.com:bad/"}).status_code == 422


def test_browser_open_keeps_web_safety_errors(browser_server, monkeypatch):
    from kova.tools import ToolError

    client, headers = browser_server

    def refuse(_args):
        raise ToolError("Kova only fetches public web pages.")

    monkeypatch.setattr(web, "_fetch", refuse)
    response = client.post("/browser/open", headers=headers, json={"url": "http://192.168.1.1/"})
    assert response.status_code == 422
    assert response.json()["detail"] == "Kova only fetches public web pages."
