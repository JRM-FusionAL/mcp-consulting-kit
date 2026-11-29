"""Social Poster: REST and mounted MCP both enforce the API key before any adapter runs.

Publishing adapters (the platform client classes in mcp_tools) are replaced by one
recording mock; a denial must leave its call list empty.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

KEY = "test-key-social"
HERE = Path(__file__).resolve().parent
COMMON = HERE.parent / "common"
CLIENT_NAMES = [
    "RedditClient",
    "TwitterClient",
    "DevtoClient",
    "LinkedInClient",
    "MastodonClient",
    "BlueskyClient",
    "HashnodeClient",
]
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(scope="module", autouse=True)
def module_env():
    mp = pytest.MonkeyPatch()
    mp.setenv("API_KEY", KEY)
    mp.delenv("API_KEYS", raising=False)
    mp.setenv("RATE_LIMIT_REQUESTS", "100000")
    yield
    mp.undo()


@pytest.fixture(scope="module")
def client(module_env):
    sys.path.insert(0, str(COMMON))
    import main

    # session_manager.run() may only run once per process, so share one client.
    with TestClient(main.app, base_url="http://localhost:8105") as c:
        yield c


@pytest.fixture(autouse=True)
def adapters(monkeypatch):
    import mcp_tools

    mock = MagicMock()
    mock.TwitterClient.return_value.post_tweet.return_value = {"id": "1", "text": "hello"}
    for name in CLIENT_NAMES:
        monkeypatch.setattr(mcp_tools, name, getattr(mock, name))
    monkeypatch.setenv("API_KEY", KEY)
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.delenv("REVOKED_API_KEYS", raising=False)
    return mock


def rpc(client, method, params=None, session=None, key=KEY, msg_id=1):
    headers = dict(MCP_HEADERS)
    if key:
        headers["X-API-Key"] = key
    if session:
        headers["mcp-session-id"] = session
    payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        payload["id"] = msg_id
    return client.post("/mcp/", json=payload, headers=headers)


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


# ── REST ──


def test_rest_anonymous_and_wrong_key_never_reach_adapter(client, adapters):
    assert client.post("/twitter/post", json={"text": "hi"}).status_code == 401
    assert client.post("/twitter/post", json={"text": "hi"}, headers={"X-API-Key": "wrong"}).status_code == 401
    assert adapters.mock_calls == []


def test_rest_missing_server_key_fails_closed(client, adapters, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    for headers in ({}, {"X-API-Key": ""}, {"X-API-Key": KEY}):
        assert client.post("/twitter/post", json={"text": "hi"}, headers=headers).status_code == 500
    assert adapters.mock_calls == []


def test_rest_authorised_publish_reaches_adapter_once(client, adapters):
    r = client.post("/twitter/post", json={"text": "hello"}, headers={"X-API-Key": KEY})
    assert r.status_code == 200
    assert adapters.TwitterClient.call_count == 1
    adapters.TwitterClient.return_value.post_tweet.assert_called_once_with("hello", reply_to="")


# ── mounted MCP ──


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
@pytest.mark.parametrize("method", ["GET", "POST", "DELETE", "PUT", "PATCH", "OPTIONS"])
def test_mcp_path_rejects_anonymous_and_wrong_key(client, adapters, path, method):
    for headers in ({}, {"X-API-Key": "wrong"}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic abc"}):
        r = client.request(
            method,
            path,
            headers={**MCP_HEADERS, **headers},
            content=json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "x_post", "arguments": {"text": "hi"}}}
            ),
            follow_redirects=False,
        )
        assert r.status_code == 401, (method, path, headers, r.status_code)
    assert adapters.mock_calls == []


def test_mcp_tool_call_without_key_never_reaches_adapter(client, adapters, session):
    r = rpc(client, "tools/call", {"name": "x_post", "arguments": {"text": "hi"}}, session=session, key=None, msg_id=3)
    assert r.status_code == 401
    r = rpc(client, "tools/call", {"name": "x_post", "arguments": {"text": "hi"}}, session=session, key="wrong", msg_id=3)
    assert r.status_code == 401
    assert adapters.mock_calls == []


def test_mcp_missing_server_key_fails_closed(client, adapters, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    for key in (None, "", KEY):
        r = rpc(client, "tools/call", {"name": "x_post", "arguments": {"text": "hi"}}, key=key)
        assert r.status_code == 500
    assert adapters.mock_calls == []


def test_mcp_authorised_publish_reaches_adapter_once(client, adapters, session):
    r = rpc(client, "tools/call", {"name": "x_post", "arguments": {"text": "hello"}}, session=session, msg_id=4)
    assert r.status_code == 200, r.text
    result = decode(r)["result"]
    assert not result.get("isError")
    assert adapters.TwitterClient.call_count == 1
    adapters.TwitterClient.return_value.post_tweet.assert_called_once_with("hello", reply_to="")


def test_mcp_bearer_key_is_accepted(client, session):
    r = client.post(
        "/mcp/",
        json={"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {}},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {KEY}", "mcp-session-id": session},
    )
    assert r.status_code == 200


def test_health_stays_public(client):
    assert client.get("/health").status_code == 200


# ── image layout ──


def test_image_layout_imports_and_protects_mcp(tmp_path):
    """Copy files the way the Dockerfile does (app files in /app, common/ in ./common)."""
    app_dir = tmp_path / "app"
    shutil.copytree(HERE, app_dir, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".env"))
    shutil.copytree(COMMON, app_dir / "common", ignore=shutil.ignore_patterns("__pycache__"))
    code = (
        "import os; os.environ['API_KEY']='k'\n"
        "import main\n"
        "from fastapi.testclient import TestClient\n"
        "c = TestClient(main.app, base_url='http://localhost:8105')\n"
        "print(c.post('/mcp/', json={}).status_code, c.get('/mcp').status_code)\n"
    )
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "API_KEY", "API_KEYS")}
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=app_dir, env=env, capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "401 401"
