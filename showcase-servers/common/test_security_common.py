from types import SimpleNamespace
import ast
import json
import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import security


def build_request(path: str = "/nl-query", ip: str = "127.0.0.1"):
    app = SimpleNamespace(
        state=SimpleNamespace(
            rate_limit_store={},
            redis_client=None,
            redis_degraded=False,
            revoked_api_keys=set(),
        )
    )
    return SimpleNamespace(
        app=app,
        client=SimpleNamespace(host=ip),
        url=SimpleNamespace(path=path),
        headers={},
    )


class FakeRedisClient:
    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.counts = {}
        self.ttls = {}

    def incr(self, key: str) -> int:
        if self.should_fail:
            raise RuntimeError("redis unavailable")
        current = self.counts.get(key, 0) + 1
        self.counts[key] = current
        return current

    def expire(self, key: str, ttl_seconds: int) -> bool:
        if self.should_fail:
            raise RuntimeError("redis unavailable")
        self.ttls[key] = ttl_seconds
        return True


def test_get_allowed_origins_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.com, https://b.com ")
    assert security.get_allowed_origins() == ["https://a.com", "https://b.com"]


def test_get_allowed_origins_rejects_wildcards(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.com, *, https://b.com")
    assert security.get_allowed_origins() == ["https://a.com", "https://b.com"]


def test_get_allowed_origins_rejects_invalid_schemes(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.com, ftp://invalid.com, https://b.com")
    assert security.get_allowed_origins() == ["https://a.com", "https://b.com"]


def test_verify_api_key_rejects_missing_config(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    with pytest.raises(HTTPException) as exc:
        security.verify_api_key(build_request(), "secret")
    assert exc.value.status_code == 500


def test_verify_api_key_rejects_invalid_key(monkeypatch):
    monkeypatch.setenv("API_KEY", "expected")
    with pytest.raises(HTTPException) as exc:
        security.verify_api_key(build_request(), "wrong")
    assert exc.value.status_code == 401


def test_verify_api_key_accepts_valid_key(monkeypatch):
    monkeypatch.setenv("API_KEY", "expected")
    security.verify_api_key(build_request(), "expected")


def test_verify_api_key_accepts_dual_rotation_keys(monkeypatch):
    monkeypatch.setenv("API_KEYS", "new-key,old-key")
    monkeypatch.delenv("API_KEY", raising=False)

    request = build_request()
    security.verify_api_key(request, "new-key")
    security.verify_api_key(request, "old-key")


def test_verify_api_key_rejects_revoked_runtime_key(monkeypatch):
    monkeypatch.setenv("API_KEYS", "new-key,old-key")
    request = build_request()

    security.revoke_api_key(request.app, "old-key")

    with pytest.raises(HTTPException) as exc:
        security.verify_api_key(request, "old-key")
    assert exc.value.status_code == 401


def test_verify_api_key_rejects_revoked_env_key(monkeypatch):
    monkeypatch.setenv("API_KEYS", "new-key,old-key")
    monkeypatch.setenv("REVOKED_API_KEYS", "old-key")

    with pytest.raises(HTTPException) as exc:
        security.verify_api_key(build_request(), "old-key")
    assert exc.value.status_code == 401


def test_enforce_rate_limit_blocks_after_limit(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request()
    security.enforce_rate_limit(request)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request)
    assert exc.value.status_code == 429


def test_enforce_rate_limit_resets_after_window(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "1")

    request = build_request()
    security.enforce_rate_limit(request)

    key = "127.0.0.1:/nl-query"
    request.app.state.rate_limit_store[key]["reset_at"] = 0

    security.enforce_rate_limit(request)


def test_enforce_rate_limit_increments_within_window(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "3")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request()
    security.enforce_rate_limit(request)
    security.enforce_rate_limit(request)

    key = "127.0.0.1:/nl-query"
    assert request.app.state.rate_limit_store[key]["count"] == 2


def test_enforce_rate_limit_uses_redis_when_available(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request()
    request.app.state.redis_client = FakeRedisClient()

    security.enforce_rate_limit(request)
    security.enforce_rate_limit(request)

    key = "rate_limit:127.0.0.1:/nl-query"
    assert request.app.state.redis_client.counts[key] == 2
    assert request.app.state.redis_client.ttls[key] == 60
    assert request.app.state.redis_degraded is False


def test_enforce_rate_limit_redis_blocks_after_limit(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request()
    request.app.state.redis_client = FakeRedisClient()

    security.enforce_rate_limit(request)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request)
    assert exc.value.status_code == 429


def test_enforce_rate_limit_falls_back_when_redis_degraded(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request()
    request.app.state.redis_client = FakeRedisClient(should_fail=True)

    security.enforce_rate_limit(request)
    security.enforce_rate_limit(request)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request)
    assert exc.value.status_code == 429
    assert request.app.state.redis_degraded is True


def test_observability_adds_request_id_header_and_logs(monkeypatch, caplog):
    monkeypatch.delenv("SERVICE_NAME", raising=False)
    monkeypatch.setenv("LOG_HEALTH_REQUESTS", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")

    app = FastAPI(title="Test Service")
    security.configure_observability(app)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)

    with caplog.at_level("INFO", logger=security.LOGGER_NAME):
        response = client.get("/ping", headers={security.REQUEST_ID_HEADER: "req-123"})

    assert response.status_code == 200
    assert response.headers[security.REQUEST_ID_HEADER] == "req-123"
    payload = json.loads(caplog.records[-1].message)
    assert payload["event"] == "http_request"
    assert payload["request_id"] == "req-123"
    assert payload["path"] == "/ping"
    assert payload["status_code"] == 200
    assert payload["service"] == "Test Service"


def test_observability_redacts_sensitive_headers(monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "INFO")

    app = FastAPI(title="Redaction Service")
    security.configure_observability(app)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)

    with caplog.at_level("INFO", logger=security.LOGGER_NAME):
        response = client.get(
            "/ping",
            headers={
                "Authorization": "Bearer super-secret-token",
                "X-API-Key": "my-api-key-value",
            },
        )

    assert response.status_code == 200
    payload = json.loads(caplog.records[-1].message)
    assert payload["headers"]["authorization"] != "Bearer super-secret-token"
    assert payload["headers"]["x-api-key"] != "my-api-key-value"


def test_sanitize_request_id_accepts_valid_format():
    valid_id = "req-123-abc"
    assert security._sanitize_request_id(valid_id) == valid_id


def test_sanitize_request_id_generates_uuid_for_invalid():
    invalid_id = "req@@@<script>"
    result = security._sanitize_request_id(invalid_id)
    assert result != invalid_id
    assert len(result) == 36  # UUID format


def test_sanitize_request_id_truncates_long_ids():
    long_id = "a" * 100
    result = security._sanitize_request_id(long_id)
    assert len(result) <= 64


def test_sanitize_request_id_generates_uuid_for_none():
    result = security._sanitize_request_id(None)
    assert len(result) == 36


def test_observability_adds_security_headers(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "INFO")

    app = FastAPI(title="Security Headers")
    security.configure_observability(app)

    @app.get("/data")
    def get_data():
        return {"value": 42}

    client = TestClient(app)
    response = client.get("/data")

    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Content-Security-Policy" in response.headers


def test_enforce_rate_limit_blocks_burst_same_route(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request = build_request(path="/api/data")
    security.enforce_rate_limit(request)
    security.enforce_rate_limit(request)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request)
    assert exc.value.status_code == 429


def test_enforce_rate_limit_per_route_isolation(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request_a = build_request(path="/api/a")
    request_b = build_request(path="/api/b")

    security.enforce_rate_limit(request_a)
    security.enforce_rate_limit(request_b)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request_a)
    assert exc.value.status_code == 429


def test_enforce_rate_limit_different_paths_tracked_separately(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    request_path_a = build_request(path="/api/query")
    request_path_b = build_request(path="/api/other")

    security.enforce_rate_limit(request_path_a)

    with pytest.raises(HTTPException) as exc:
        security.enforce_rate_limit(request_path_a)
    assert exc.value.status_code == 429

    security.enforce_rate_limit(request_path_b)


def test_observability_skips_health_logs_by_default(monkeypatch, caplog):
    monkeypatch.setenv("LOG_HEALTH_REQUESTS", "false")

    app = FastAPI(title="Health Test")
    security.configure_observability(app)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    client = TestClient(app)
    caplog.clear()
    with caplog.at_level("INFO", logger=security.LOGGER_NAME):
        response = client.get("/health")

    assert response.status_code == 200
    assert len(caplog.records) == 0


def test_observability_logs_health_when_enabled(monkeypatch, caplog):
    monkeypatch.setenv("LOG_HEALTH_REQUESTS", "true")

    app = FastAPI(title="Health Logging")
    security.configure_observability(app)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    client = TestClient(app)

    with caplog.at_level("INFO", logger=security.LOGGER_NAME):
        response = client.get("/health")

    assert response.status_code == 200
    payload = json.loads(caplog.records[-1].message)
    assert payload["path"] == "/health"


def test_role_scoped_keys_do_not_escalate_read_to_write(monkeypatch):
    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.setenv("API_WRITE_KEYS", "synthetic-writer")
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    request = build_request()

    security._verify_api_key(request, "synthetic-reader", "read")
    security._verify_api_key(request, "synthetic-writer", "read")
    security._verify_api_key(request, "synthetic-writer", "write")
    with pytest.raises(HTTPException) as denied:
        security._verify_api_key(request, "synthetic-reader", "write")
    assert denied.value.status_code == 401


def test_read_only_alias_collision_with_legacy_full_access_fails_closed(monkeypatch):
    monkeypatch.setenv("API_READ_KEYS", "same-synthetic-key")
    monkeypatch.setenv("API_KEY", "same-synthetic-key")
    monkeypatch.delenv("API_KEYS", raising=False)
    with pytest.raises(HTTPException) as denied:
        security._verify_api_key(build_request(), "same-synthetic-key", "write")
    assert denied.value.status_code == 500
    assert "full-access legacy" in denied.value.detail


def test_mounted_mcp_denies_read_alias_for_write_tool_before_dispatch(monkeypatch):
    from mcp_auth import protect_mcp

    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.setenv("API_WRITE_KEYS", "synthetic-writer")
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    app = FastAPI()
    dispatched = []
    protect_mcp(app, security.verify_api_key, security.verify_write_api_key, {
        "stripe_customer_lookup": "read", "slack_send": "write",
    })

    @app.post("/mcp/")
    async def mcp_endpoint(payload: dict):
        dispatched.append(payload)
        return {"ok": True}

    client = TestClient(app)
    write_call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "slack_send", "arguments": {}}}
    response = client.post("/mcp/", json=write_call, headers={"X-API-Key": "synthetic-reader"})
    assert response.status_code == 401
    assert dispatched == []

    response = client.post("/mcp/", json=write_call, headers={"X-API-Key": "synthetic-writer"})
    assert response.status_code == 200
    assert len(dispatched) == 1

    unknown_call = {**write_call, "params": {"name": "future_tool", "arguments": {}}}
    response = client.post("/mcp/", json=unknown_call, headers={"X-API-Key": "synthetic-reader"})
    assert response.status_code == 403
    assert len(dispatched) == 1

    batch = [write_call, {**write_call, "params": {"name": "stripe_customer_lookup", "arguments": {}}}]
    response = client.post("/mcp/", json=batch, headers={"X-API-Key": "synthetic-reader"})
    assert response.status_code == 403
    assert len(dispatched) == 1


def _asgi_scope(headers):
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": "/mcp/", "raw_path": b"/mcp/",
        "query_string": b"", "root_path": "", "headers": headers,
        "client": ("127.0.0.1", 12345), "server": ("testserver", 80),
    }


def test_mcp_auth_checks_credentials_before_receiving_any_body(monkeypatch):
    from mcp_auth import protect_mcp

    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.delenv("API_WRITE_KEYS", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    app = FastAPI()
    protect_mcp(app, security.verify_api_key, security.verify_write_api_key, {"safe_read": "read"})
    received = []
    sent = []

    async def receive():
        received.append(True)
        raise AssertionError("body must not be read before authentication")

    async def send(message):
        sent.append(message)

    asyncio.run(app(_asgi_scope([(b"host", b"testserver"), (b"x-api-key", b"wrong")]), receive, send))
    assert received == []
    assert next(item for item in sent if item["type"] == "http.response.start")["status"] == 401


def test_mcp_auth_counts_chunked_bytes_and_replays_bounded_body(monkeypatch):
    from mcp_auth import MAX_MCP_BODY_BYTES, protect_mcp

    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.setenv("API_WRITE_KEYS", "synthetic-writer")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    app = FastAPI()
    dispatched = []
    protect_mcp(app, security.verify_api_key, security.verify_write_api_key, {"write_tool": "write"})

    @app.post("/mcp/")
    async def endpoint(payload: dict):
        dispatched.append(payload)
        return {"ok": True}

    body = json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "write_tool"}}).encode()
    split = len(body) // 2
    chunks = [body[:split], body[split:]]
    index = 0
    responses = []

    async def receive():
        nonlocal index
        if index >= len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[index]
        more = index < len(chunks) - 1
        index += 1
        return {"type": "http.request", "body": chunk, "more_body": more}

    async def send(message):
        responses.append(message)

    headers = [(b"host", b"testserver"), (b"content-type", b"application/json"), (b"x-api-key", b"synthetic-writer")]
    asyncio.run(app(_asgi_scope(headers), receive, send))
    assert dispatched == [{"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "write_tool"}}], responses
    assert next(item for item in responses if item["type"] == "http.response.start")["status"] == 200

    dispatched.clear()
    oversized_chunks = [b"x" * MAX_MCP_BODY_BYTES, b"y"]
    index = 0
    responses.clear()

    async def oversized_receive():
        nonlocal index
        if index >= len(oversized_chunks):
            return {"type": "http.disconnect"}
        chunk = oversized_chunks[index]
        more = index < len(oversized_chunks) - 1
        index += 1
        return {"type": "http.request", "body": chunk, "more_body": more}

    asyncio.run(app(_asgi_scope(headers), oversized_receive, send))
    assert dispatched == []
    assert next(item for item in responses if item["type"] == "http.response.start")["status"] == 413


def test_mcp_auth_caps_zero_byte_chunk_events(monkeypatch):
    from mcp_auth import MAX_MCP_BODY_EVENTS, protect_mcp

    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.delenv("API_WRITE_KEYS", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    app = FastAPI()
    protect_mcp(app, security.verify_api_key, tool_roles={"safe_read": "read"})
    sent = []
    calls = 0

    @app.post("/mcp/")
    async def endpoint(payload: dict):
        pytest.fail("excessive chunk events must not dispatch")

    async def receive():
        nonlocal calls
        calls += 1
        return {"type": "http.request", "body": b"", "more_body": True}

    async def send(message):
        sent.append(message)

    asyncio.run(app(_asgi_scope([(b"host", b"testserver"), (b"x-api-key", b"synthetic-reader")]), receive, send))
    assert calls == MAX_MCP_BODY_EVENTS + 1
    assert next(item for item in sent if item["type"] == "http.response.start")["status"] == 413


def test_intelligence_receiver_classifies_all_current_tools_as_read_only():
    source = Path(__file__).resolve().parents[2] / "intelligence_mcp.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "protect_mcp"
    ]
    assert len(calls) == 1
    roles = next(keyword.value for keyword in calls[0].keywords if keyword.arg == "tool_roles")
    assert ast.literal_eval(roles) == {
        "intelligence_get_hot_topics": "read",
        "intelligence_find_business_leads": "read",
        "intelligence_get_trending_repos": "read",
        "intelligence_daily_pulse": "read",
    }
