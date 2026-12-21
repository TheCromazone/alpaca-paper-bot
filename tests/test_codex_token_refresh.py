"""Checks for the forced Codex OAuth refresh path (openai_client)."""
from types import SimpleNamespace

import pytest

from bot.llm import openai_client


def test_force_refresh_without_cached_tokens_raises_actionable_error(monkeypatch):
    from codex_auth.tokens import TokenStore

    monkeypatch.setattr(TokenStore, "load", lambda self: None)
    with pytest.raises(RuntimeError, match="_codex_oauth_bootstrap"):
        openai_client.force_token_refresh()


def test_create_turn_retries_once_on_auth_error(monkeypatch):
    """A 401 must trigger force_token_refresh + client rebuild + one retry."""
    import httpx
    from openai import AuthenticationError

    calls = {"create": 0, "refresh": 0, "rebuilt": 0}

    class FakeResponses:
        def create(self, **_kw):
            calls["create"] += 1
            if calls["create"] == 1:
                req = httpx.Request("POST", "http://x")
                resp = httpx.Response(401, request=req)
                raise AuthenticationError("token_expired", response=resp, body=None)
            # completed with no output items (an empty stream is an error now)
            return iter([SimpleNamespace(type="response.completed", response=SimpleNamespace(usage=None))])

    class FakeClient:
        def __init__(self):
            calls["rebuilt"] += 1
            self.responses = FakeResponses()

    monkeypatch.setattr(openai_client, "OpenAI", FakeClient)
    monkeypatch.setattr(
        openai_client, "force_token_refresh", lambda: calls.__setitem__("refresh", 1)
    )

    client = openai_client.CodexClient(model="test-model")
    turn = client.create_turn(system=[], messages=[], tools=[])
    assert calls == {"create": 2, "refresh": 1, "rebuilt": 2}
    assert turn.stop_reason == "end_turn"
