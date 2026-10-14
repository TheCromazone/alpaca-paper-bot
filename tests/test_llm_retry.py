"""Transient provider failures back off and retry; our own faults don't."""
from __future__ import annotations

from bot import main
from bot.config import LLM_ROUTINE_RETRY_DELAYS_SECONDS
from bot.db import LLMRun, SessionLocal


def _run(status: str, error: str | None):
    with SessionLocal.begin() as s:
        r = LLMRun(routine="execute", model="m", status=status, error=error, tool_trace=[])
        s.add(r)
        s.flush()
        return r.id


def test_overload_backs_off_then_succeeds(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    outcomes = iter([("failed", "APIError('Our servers are currently overloaded.')")] * 3 + [("ok", None)])
    calls = []

    def run_fn():
        calls.append(1)
        return _run(*next(outcomes))

    main._run_llm_with_retry(run_fn)
    assert len(calls) == 4
    assert slept == list(LLM_ROUTINE_RETRY_DELAYS_SECONDS)


def test_gives_up_after_the_schedule(monkeypatch):
    monkeypatch.setattr(main.time, "sleep", lambda *_: None)
    calls = []

    def run_fn():
        calls.append(1)
        return _run("failed", "APIError('overloaded')")

    main._run_llm_with_retry(run_fn)
    assert len(calls) == len(LLM_ROUTINE_RETRY_DELAYS_SECONDS) + 1


def test_own_faults_are_not_retried(monkeypatch):
    monkeypatch.setattr(main.time, "sleep", lambda *_: None)
    calls = []

    def run_fn():
        calls.append(1)
        return _run("failed", "hit 20-iteration ceiling without end_turn")

    main._run_llm_with_retry(run_fn)
    assert len(calls) == 1
