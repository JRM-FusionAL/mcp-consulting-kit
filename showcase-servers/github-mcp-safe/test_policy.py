"""GitHub access-policy tests use only an in-memory HTTPX transport."""

import asyncio
import pathlib
import sys

import httpx
import pytest

SERVICE = pathlib.Path(__file__).resolve().parent
if str(SERVICE) not in sys.path:
    sys.path.insert(0, str(SERVICE))

import mcp_tools
from policy import PolicyError, normalize_repo


@pytest.fixture
def fake_github(monkeypatch):
    calls = []
    real_client = httpx.AsyncClient

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/issues") and request.method == "GET":
            return httpx.Response(200, json=[])
        if request.url.path.endswith("/issues") and request.method == "POST":
            return httpx.Response(201, json={
                "number": 17, "html_url": "https://github.com/acme/widget/issues/17",
                "title": "Synthetic issue",
            })
        if request.url.path.endswith("/graphql"):
            return httpx.Response(200, json={"data": {"repository": {"issues": {"nodes": []}}}})
        if request.url.path.endswith("/rate_limit"):
            return httpx.Response(200, json={"resources": {}})
        return httpx.Response(404, json={"message": "unexpected fake route"})

    def client_factory(*args, **kwargs):
        assert kwargs.get("follow_redirects") is False
        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(mcp_tools.httpx, "AsyncClient", client_factory)
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-read-token")
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.com")
    monkeypatch.delenv("GITHUB_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_WRITES_ENABLED", raising=False)
    monkeypatch.delenv("GITHUB_ALLOWED_REPOS", raising=False)
    mcp_tools._limiter = mcp_tools.GitHubRateLimiter()
    yield calls


def test_list_issues_uses_read_token_and_configured_api_origin(fake_github):
    result = asyncio.run(mcp_tools.list_issues("Acme/Widget"))
    assert result == {"repo": "acme/widget", "count": 0, "issues": []}
    request = fake_github[0]
    assert request.url == "https://api.github.com/repos/acme/widget/issues?state=open&per_page=30"
    assert request.headers["Authorization"] == "Bearer synthetic-read-token"
    assert len(fake_github) == 1


def test_writes_are_off_by_default_and_refused_before_http(fake_github):
    with pytest.raises(PolicyError, match="writes are disabled"):
        asyncio.run(mcp_tools.create_issue("acme/widget", "Synthetic"))
    assert fake_github == []


def test_write_requires_owner_approved_repo_and_uses_different_write_token(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_WRITES_ENABLED", "true")
    monkeypatch.setenv("GITHUB_WRITE_TOKEN", "synthetic-write-token")
    monkeypatch.setenv("GITHUB_ALLOWED_REPOS", "acme/widget")

    with pytest.raises(PolicyError, match="not in GITHUB_ALLOWED_REPOS"):
        asyncio.run(mcp_tools.create_issue("acme/other", "Synthetic"))
    assert fake_github == []

    result = asyncio.run(mcp_tools.create_issue("ACME/Widget", "Synthetic"))
    assert result["number"] == 17
    request = fake_github[0]
    assert request.headers["Authorization"] == "Bearer synthetic-write-token"
    assert request.url.host == "api.github.com"


def test_write_token_cannot_equal_read_token(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_WRITES_ENABLED", "true")
    monkeypatch.setenv("GITHUB_WRITE_TOKEN", "synthetic-read-token")
    monkeypatch.setenv("GITHUB_ALLOWED_REPOS", "acme/widget")
    with pytest.raises(PolicyError, match="must differ"):
        asyncio.run(mcp_tools.create_issue("acme/widget", "Synthetic"))
    assert fake_github == []


def test_configured_repo_allowlist_applies_to_reads(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_ALLOWED_REPOS", "acme/approved")
    with pytest.raises(PolicyError, match="not in GITHUB_ALLOWED_REPOS"):
        asyncio.run(mcp_tools.list_issues("acme/other"))
    assert fake_github == []


@pytest.mark.parametrize("origin", [
    "http://api.github.com",
    "https://user:pass@api.github.com",
    "https://api.github.com/path?query=1",
    "https://api.github.com/path#fragment",
])
def test_rejects_malformed_or_insecure_configured_api_origin(fake_github, monkeypatch, origin):
    monkeypatch.setenv("GITHUB_API_URL", origin)
    with pytest.raises(PolicyError):
        asyncio.run(mcp_tools.list_issues("acme/widget"))
    assert fake_github == []


def test_enterprise_api_path_is_pinned_to_configured_origin(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_API_URL", "https://github.example.test/api/v3")
    asyncio.run(mcp_tools.list_issues("acme/widget"))
    request = fake_github[0]
    assert request.url == "https://github.example.test/api/v3/repos/acme/widget/issues?state=open&per_page=30"


def test_enterprise_graphql_uses_configured_api_origin(fake_github, monkeypatch):
    monkeypatch.setenv("GITHUB_API_URL", "https://github.example.test/api/v3")
    asyncio.run(mcp_tools.bulk_analyze_issues("acme/widget"))
    request = fake_github[0]
    assert request.url == "https://github.example.test/api/graphql"
    assert request.headers["Authorization"] == "Bearer synthetic-read-token"


def test_repo_names_cannot_inject_api_path():
    with pytest.raises(PolicyError):
        normalize_repo("acme/widget/issues")
