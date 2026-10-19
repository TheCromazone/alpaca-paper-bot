"""Local-model routine backend: message conversion and the runner path."""
from __future__ import annotations

from bot.config import settings
from bot.db import LLMRun, SessionLocal
from bot.llm import ollama_client, runner


def test_anthropic_history_converts_to_ollama_messages():
    hist = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "hmm"},
            {"type": "text", "text": "checking"},
            {"type": "tool_use", "id": "t1", "name": "get_portfolio", "input": {}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "{\"equity\": 1}"},
            {"type": "tool_result", "tool_use_id": "t1", "content": "nope", "is_error": True},
        ]},
    ]
    out = ollama_client.anthropic_to_ollama(hist)
    assert out[0] == {"role": "user", "content": "go"}
    assert out[1]["content"] == "checking"
    assert out[1]["tool_calls"][0]["function"] == {"name": "get_portfolio", "arguments": {}}
    assert out[2] == {"role": "tool", "tool_call_id": "t1", "tool_name": "get_portfolio",
                      "content": "{\"equity\": 1}"}
    assert out[3]["content"] == "Error: nope"


def test_routine_client_returns_runner_shaped_turns(monkeypatch):
    seen = {}

    def fake_chat(**kw):
        seen.update(kw)
        return ollama_client.Turn(text="ok", tool_calls=[{"id": "c1", "name": "get_portfolio", "args": {}}],
                                  eval_count=5, prompt_eval_count=7, done_reason="stop")
    monkeypatch.setattr(ollama_client, "chat", fake_chat)
    t = ollama_client.RoutineClient().create_turn(
        system=[{"type": "text", "text": "A"}, {"type": "text", "text": "B"}],
        messages=[{"role": "user", "content": "go"}],
        tools=[{"name": "get_portfolio", "description": "d", "input_schema": {"type": "object"}}])
    assert seen["system"] == "A\n\nB" and seen["tools"][0]["parameters"] == {"type": "object"}
    assert t.stop_reason == "tool_use"
    assert t.content == [{"type": "text", "text": "ok"},
                         {"type": "tool_use", "id": "c1", "name": "get_portfolio", "input": {}}]
    assert (t.input_tokens, t.output_tokens, t.usd_cost) == (7, 5, 0.0)


def test_runner_override_drives_the_local_model(monkeypatch):
    monkeypatch.setattr(runner.time, "sleep", lambda *_: None)

    class Done:
        def __init__(self, **_):
            pass

        def create_turn(self, **_):
            from bot.llm.anthropic_client import Turn
            return Turn(stop_reason="end_turn", content=[{"type": "text", "text": "logged"}])
    monkeypatch.setattr(ollama_client, "RoutineClient", Done)
    with runner.provider_override("ollama"):
        run_id = runner.run_routine("close")
    with SessionLocal() as s:
        row = s.get(LLMRun, run_id)
    assert row.status == "ok" and row.model == settings.chat_model
