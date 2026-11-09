"""TunnelKeyMiddleware: direct localhost stays open, anything proxied needs X-Api-Key."""
from __future__ import annotations

from fastapi.testclient import TestClient

from api.main import app
from bot.config import settings

LOCAL = TestClient(app, base_url="http://127.0.0.1:8765")
FUNNEL = TestClient(app, base_url="https://pc.tailnet.ts.net")


def test_direct_localhost_needs_no_key(monkeypatch):
    monkeypatch.setattr(settings, "api_token", "s3cret")
    assert LOCAL.get("/health").status_code == 200


def test_proxied_request_needs_the_key(monkeypatch):
    monkeypatch.setattr(settings, "api_token", "s3cret")
    assert FUNNEL.get("/health").status_code == 401
    assert FUNNEL.get("/health", headers={"x-api-key": "wrong"}).status_code == 401
    assert FUNNEL.get("/health", headers={"x-api-key": "s3cret"}).status_code == 200
    # A tunnel that rewrites Host to loopback still adds forwarding headers.
    assert LOCAL.get("/health", headers={"x-forwarded-for": "203.0.113.9"}).status_code == 401
    assert LOCAL.post("/agent/pause", json={"paused": True},
                      headers={"x-forwarded-for": "203.0.113.9"}).status_code == 401


def test_no_token_configured_refuses_every_proxied_request(monkeypatch):
    monkeypatch.setattr(settings, "api_token", "")
    assert FUNNEL.get("/health", headers={"x-api-key": ""}).status_code == 401
