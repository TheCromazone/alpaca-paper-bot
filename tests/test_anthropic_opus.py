"""Opus 5.6 on the Anthropic path: the request the real SDK puts on the wire,
how the response is parsed and priced, and how the runner treats pause_turn /
refusal / max_tokens. Offline — the SDK talks to an httpx MockTransport and
the runner to scripted turns over an in-memory DB."""
import json

import httpx
import pytest
from anthropic import Anthropic
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from bot.config import LLM_EFFORT_BY_ROUTINE, LLM_MAX_OUTPUT_TOKENS, settings
from bot.db import Base, LLMRun
from bot.llm import runner
from bot.llm.anthropic_client import AnthropicClient, Turn, compute_cost_usd


def test_opus_5x_pricing_is_not_shadowed_by_the_opus5_row():
    for model in ("claude-opus-5-6", "claude-opus-5-5"):
        assert compute_cost_usd(model, 10**6, 10**6, 10**6, 10**6, 0) == pytest.approx(4 + 20 + 0.20 + 5)
    assert compute_cost_usd("claude-opus-5", 10**6, 0, 0, 0, 0) == pytest.approx(5)
    assert compute_cost_usd("some-future-model", 10**6, 0, 0, 0, 1000) == pytest.approx(5 + 10)


def test_create_turn_wire_shape_and_parsing():
    seen = {}

    def handler(req):
        seen["beta"] = req.headers.get("anthropic-beta")
        seen["body"] = json.loads(req.content)
        # A refusal fallback served this turn: Opus 4.8 answered, marked by a
        # leading ``fallback`` block.
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant",
            "model": "claude-opus-4-8", "stop_reason": "tool_use", "stop_sequence": None,
            "content": [
                {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}},
                {"type": "thinking", "thinking": "", "signature": "sig"},
                {"type": "tool_use", "id": "toolu_1", "name": "get_portfolio", "input": {}},
            ],
            "usage": {"input_tokens": 10**6, "output_tokens": 0, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0, "server_tool_use": {"web_search_requests": 1}},
        })

    client = AnthropicClient(api_key="k", model="claude-opus-5-6", effort="high")
    client.client = Anthropic(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    turn = client.create_turn(
        system=[{"type": "text", "text": "rules"}],
        messages=[{"role": "user", "content": "go"}],
        tools=[],
        enable_web_search=True,
    )

    body = seen["body"]
    assert seen["beta"] == "server-side-fallback-2026-07-01"
    assert body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-6"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "high"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["max_tokens"] == LLM_MAX_OUTPUT_TOKENS
    assert body["tools"] == [{"type": "web_search_20260318", "name": "web_search", "max_uses": 5}]

    # Every block goes back as it came, the fallback marker in its place.
    assert turn.content == [
        {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}},
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "tool_use", "id": "toolu_1", "name": "get_portfolio", "input": {}},
    ]
    assert turn.web_search_calls == 1
    # Priced at the serving model's rate (Opus 4.8: $5/M in) + one search.
    assert turn.usd_cost == pytest.approx(5.00 + 0.01)


def _tool_use(name):
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": {}}


@pytest.mark.parametrize("final_stop, final_details, expected_error", [
    ("max_tokens", None, "hit max_tokens"),
    ("refusal", {"type": "refusal", "category": "bio"}, "refusal (category=bio)"),
])
def test_runner_resumes_pause_turn_and_never_runs_tools_from_a_bad_turn(
    monkeypatch, final_stop, final_details, expected_error,
):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(runner, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(runner, "LLM_TURN_THROTTLE_SECONDS", 0)
    monkeypatch.setattr(settings, "llm_provider", "anthropic")
    monkeypatch.setattr(settings, "anthropic_api_key", "k")
    monkeypatch.setattr(runner.prompts, "build_system_messages", lambda *a, **k: [{"type": "text", "text": "rules"}])
    monkeypatch.setattr(runner.prompts, "user_prompt_for", lambda routine: "go")
    monkeypatch.setattr(runner.tools, "tools_for_routine", lambda routine, exclude=(): [])
    monkeypatch.setattr(runner.tools, "routine_allows", lambda name, routine: True)
    ran = []
    monkeypatch.setattr(runner.tools, "handler_for", lambda name: lambda args: ran.append(name) or {"ok": True})

    turns = [
        Turn("pause_turn", [{"type": "server_tool_use", "id": "srv_1", "name": "web_search", "input": {"query": "x"}}], usd_cost=0.01),
        Turn("tool_use", [_tool_use("get_portfolio")], usd_cost=0.02),
        Turn(final_stop, [_tool_use("place_buy")], usd_cost=0.03, stop_details=final_details),
    ]
    sent, built = [], {}

    class FakeClient:
        def create_turn(self, **kw):
            sent.append(list(kw["messages"]))
            return turns.pop(0)

    monkeypatch.setattr(runner, "AnthropicClient", lambda **kw: built.update(kw) or FakeClient())

    run_id = runner.run_routine("execute")

    assert built["effort"] == LLM_EFFORT_BY_ROUTINE["execute"]
    # pause_turn resumes by re-sending as-is: no extra user message.
    assert sent[1][-1]["role"] == "assistant"
    assert ran == ["get_portfolio"]  # place_buy from the bad turn never ran
    with runner.SessionLocal() as s:
        row = s.get(LLMRun, run_id)
    assert row.status == "failed"
    assert expected_error in row.error
    assert row.tool_calls == 1
    assert row.usd_cost == pytest.approx(0.06)
