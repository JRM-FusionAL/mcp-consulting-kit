"""REST and MCP entry points with a fake resolver/transport (no real sockets)."""

import json
import socket

import pytest
from fastapi.testclient import TestClient

import safe_fetch
from test_safe_fetch import PUBLIC_IP, RSS, FakeBackend, FakeResolver, http_response

KEY = "test-key-content"
HTML = b"<html><head><title> Hello </title></head><body><p>First para</p><p>Second</p></body></html>"


def feed_with(count: int) -> bytes:
    items = "".join(
        f"<item><title>T{i}</title><link>https://example.com/{i}</link><description>d{i}</description></item>"
        for i in range(count)
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Big</title>{items}</channel></rss>'.encode()


@pytest.fixture(scope="module")
def app_module():
    import os

    os.environ["API_KEY"] = KEY
    os.environ.pop("API_KEYS", None)
    import main

    return main


@pytest.fixture(scope="module")
def client(app_module):
    # session_manager.run() may only run once per process, so share one client.
    with TestClient(app_module.app, base_url="http://localhost") as c:
        yield c


@pytest.fixture(autouse=True)
def env_and_net(monkeypatch):
    monkeypatch.setenv("API_KEY", KEY)
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.delenv("REVOKED_API_KEYS", raising=False)

    def boom(*a, **k):
        raise AssertionError("real network access attempted")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    resolver = FakeResolver(
        {"feeds.example.com": [PUBLIC_IP], "internal.example.com": ["10.9.9.9"], "localhost": ["127.0.0.1"]}
    )
    backend = FakeBackend({"feeds.example.com": http_response(RSS)})
    monkeypatch.setattr(safe_fetch, "DEFAULT_RESOLVER", resolver)
    monkeypatch.setattr(safe_fetch, "DEFAULT_NETWORK_BACKEND", backend)
    return backend


@pytest.fixture
def backend(env_and_net):
    return env_and_net


AUTH = {"X-API-Key": KEY}

# ── REST ──


def test_rest_public_feed_still_parses(client, backend):
    r = client.post("/rss/parse", json={"url": "http://feeds.example.com/rss", "limit": 5}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["feed_title"] == "Public Feed"
    assert [e["title"] for e in body["entries"]] == ["One", "Two"]
    assert backend.connections == [(PUBLIC_IP, 80)]


def test_rest_feed_entries_are_bounded(client, backend):
    backend.routes["feeds.example.com"] = http_response(feed_with(150))
    r = client.post("/rss/parse", json={"url": "http://feeds.example.com/", "limit": 100000}, headers=AUTH)
    assert len(r.json()["entries"]) == 100
    r = client.post("/rss/parse", json={"url": "http://feeds.example.com/", "limit": -1}, headers=AUTH)
    assert len(r.json()["entries"]) == 1


def test_rest_html_scrape_still_works(client, backend):
    backend.routes["feeds.example.com"] = http_response(HTML)
    r = client.post("/scrape/article", json={"url": "http://feeds.example.com/p"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json()["title"] == "Hello"
    assert "First para" in r.json()["text"]


@pytest.mark.parametrize("route", ["/rss/parse", "/scrape/article", "/scrape/links", "/scrape/tables"])
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://localhost/",
        "http://internal.example.com/",
        "file:///etc/passwd",
    ],
)
def test_rest_forbidden_destinations_make_no_connection(client, backend, route, url):
    r = client.post(route, json={"url": url}, headers=AUTH)
    assert r.status_code == 400
    assert any(s in r.json()["detail"] for s in ("private or internal", "Only http"))
    assert backend.connections == []


def test_rest_redirect_to_private_address_is_blocked(client, backend):
    backend.routes["feeds.example.com"] = http_response(b"", status=302, headers={"Location": "http://10.0.0.5/x"})
    for route in ("/rss/parse", "/scrape/article"):
        r = client.post(route, json={"url": "http://feeds.example.com/"}, headers=AUTH)
        assert r.status_code == 400
    assert set(backend.connections) == {(PUBLIC_IP, 80)}


def test_rest_oversized_response_is_rejected(client, backend, monkeypatch):
    monkeypatch.setattr(safe_fetch, "MAX_RESPONSE_BYTES", 2048)
    backend.routes["feeds.example.com"] = http_response(b"z" * (3 * 1024 * 1024), length=False)
    r = client.post("/scrape/article", json={"url": "http://feeds.example.com/"}, headers=AUTH)
    assert r.status_code == 400
    assert "larger than the allowed size" in r.json()["detail"]
    assert backend.delivered < 200 * 1024


def test_rest_still_requires_key(client, backend):
    assert client.post("/rss/parse", json={"url": "http://feeds.example.com/"}).status_code == 401
    assert backend.connections == []


# ── MCP ──

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client, method, params=None, session=None, key=KEY, msg_id=1, path="/mcp/"):
    headers = dict(MCP_HEADERS)
    if key:
        headers["X-API-Key"] = key
    if session:
        headers["mcp-session-id"] = session
    payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        payload["id"] = msg_id
    return client.post(path, json=payload, headers=headers)


def decode(resp):
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise AssertionError(f"no data frame: {resp.text!r}")
    return resp.json()


@pytest.fixture
def session(client):
    r = rpc(
        client,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    )
    assert r.status_code == 200, r.text
    sid = r.headers["mcp-session-id"]
    rpc(client, "notifications/initialized", session=sid, msg_id=None)
    return sid


def call_tool(client, session, name, arguments):
    r = rpc(client, "tools/call", {"name": name, "arguments": arguments}, session=session, msg_id=2)
    assert r.status_code == 200, r.text
    return decode(r)["result"]


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "PUT", "OPTIONS"])
def test_mcp_path_rejects_anonymous_and_wrong_key(client, backend, path, method):
    for headers in ({}, {"X-API-Key": "wrong"}, {"Authorization": "Bearer wrong"}):
        r = client.request(method, path, headers={**MCP_HEADERS, **headers}, content=b"{}", follow_redirects=False)
        assert r.status_code == 401, (method, path, headers, r.status_code)
    assert backend.connections == []


def test_mcp_fails_closed_without_server_key(client, backend, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    for key in (None, "", KEY):
        r = rpc(client, "tools/list", key=key)
        assert r.status_code == 500
    assert backend.connections == []


def test_mcp_authorised_public_feed_parses(client, backend, session):
    result = call_tool(client, session, "parse_rss", {"url": "http://feeds.example.com/rss", "limit": 5})
    assert not result.get("isError")
    payload = json.loads(result["content"][0]["text"])
    assert payload["feed_title"] == "Public Feed"
    assert [e["title"] for e in payload["entries"]] == ["One", "Two"]
    assert backend.connections == [(PUBLIC_IP, 80)]


def test_mcp_bearer_key_is_accepted(client, session):
    r = client.post(
        "/mcp/",
        json={"jsonrpc": "2.0", "id": 9, "method": "tools/list", "params": {}},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {KEY}", "mcp-session-id": session},
    )
    assert r.status_code == 200


@pytest.mark.parametrize("tool", ["parse_rss", "scrape_article", "scrape_links", "scrape_tables"])
@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://10.0.0.5/", "http://169.254.169.254/", "http://[::1]/", "http://internal.example.com/"]
)
def test_mcp_forbidden_destinations_make_no_connection(client, backend, session, tool, url):
    result = call_tool(client, session, tool, {"url": url})
    assert result.get("isError") is True
    assert "private or internal" in result["content"][0]["text"]
    assert backend.connections == []
