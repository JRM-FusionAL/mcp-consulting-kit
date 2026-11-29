"""Receiver contract tests: read aliases must not dispatch write operations."""
import os

os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")

from fastapi.testclient import TestClient

import main


def test_read_alias_denied_on_write_and_write_alias_allowed(monkeypatch):
    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.setenv("API_WRITE_KEYS", "synthetic-writer")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    calls = []
    monkeypatch.setattr(main, "send_slack_message", lambda payload: calls.append(payload) or {"ok": True})
    client = TestClient(main.app)

    denied = client.post("/slack/send", json={"channel": "fixture", "text": "test"}, headers={"X-API-Key": "synthetic-reader"})
    assert denied.status_code == 401
    assert calls == []

    allowed = client.post("/slack/send", json={"channel": "fixture", "text": "test"}, headers={"X-API-Key": "synthetic-writer"})
    assert allowed.status_code == 200
    assert len(calls) == 1


def test_read_alias_remains_valid_for_read_endpoint(monkeypatch):
    monkeypatch.setenv("API_READ_KEYS", "synthetic-reader")
    monkeypatch.setenv("API_WRITE_KEYS", "synthetic-writer")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.setattr(main, "lookup_stripe_customer", lambda payload: {"customer": {"id": payload.customer_id}, "charges": [], "subscriptions": []})
    response = TestClient(main.app).post("/stripe/customer", json={"customer_id": "cus_fixture"}, headers={"X-API-Key": "synthetic-reader"})
    assert response.status_code == 200
    assert response.json()["customer"]["id"] == "cus_fixture"
