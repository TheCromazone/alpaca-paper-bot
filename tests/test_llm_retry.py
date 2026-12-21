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


QUOTA = "RateLimitError(\"Error code: 429 - {'error': {'type': 'usage_limit_reached'}}\")"


def _record_backends(monkeypatch, outcomes):
    from bot.llm import runner
    seen: list = []
    it = iter(outcomes)

    def run_fn():
        seen.append(runner._provider_override.get())
        return _run(*next(it))
    return seen, run_fn


def test_quota_switches_to_the_fallback_at_once(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    monkeypatch.setattr(main, "_fallback_provider", lambda: "ollama")
    seen, run_fn = _record_backends(monkeypatch, [("failed", QUOTA), ("ok", None)])
    main._run_llm_with_retry(run_fn)
    assert seen == [None, "ollama"] and slept == []


def test_no_backoff_goes_to_the_fallback_once_and_never_sleeps(monkeypatch):
    # The premarket catch-up and rule-fired briefs: Nov 12–18 2026 lost five
    # premarkets to the Codex weekly quota because they ran with no fallback.
    slept: list[float] = []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    monkeypatch.setattr(main, "_fallback_provider", lambda: "ollama")
    seen, run_fn = _record_backends(monkeypatch, [("failed", QUOTA), ("ok", None)])
    main._run_llm_with_retry(run_fn, backoff=False)
    assert seen == [None, "ollama"]
    seen, run_fn = _record_backends(monkeypatch, [("failed", "ReadError('connection reset')")] * 2)
    main._run_llm_with_retry(run_fn, backoff=False)
    assert seen == [None, "ollama"]  # the fallback failed too: stop, don't loop
    monkeypatch.setattr(main, "_fallback_provider", lambda: None)
    seen, run_fn = _record_backends(monkeypatch, [("failed", QUOTA)])
    main._run_llm_with_retry(run_fn, backoff=False)
    assert seen == [None] and slept == []


def test_last_retry_runs_on_the_fallback(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    monkeypatch.setattr(main, "_fallback_provider", lambda: "ollama")
    seen, run_fn = _record_backends(monkeypatch, [("failed", "APIError('overloaded')")] * 3 + [("ok", None)])
    main._run_llm_with_retry(run_fn)
    assert seen == [None, None, None, "ollama"]
    assert slept == list(LLM_ROUTINE_RETRY_DELAYS_SECONDS)


def test_execute_runs_a_missed_premarket_first(monkeypatch):
    from bot.routines import execute, premarket
    order: list[str] = []

    def routine(name):
        def run():
            order.append(name)
            with SessionLocal.begin() as s:
                r = LLMRun(routine=name, model="m", status="ok", tool_trace=[])
                s.add(r)
                s.flush()
                return r.id
        return run

    monkeypatch.setattr(main, "_is_trading_day", lambda: True)
    monkeypatch.setattr(premarket, "run", routine("premarket"))
    monkeypatch.setattr(execute, "run", routine("execute"))
    main._llm_execute()  # scheduler was down at 07:00 ET: nothing on record today
    assert order == ["premarket", "execute"]
    main._llm_execute()  # premarket is on record now
    assert order == ["premarket", "execute", "execute"]


def test_no_fallback_keeps_the_old_schedule(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(main.time, "sleep", slept.append)
    seen, run_fn = _record_backends(monkeypatch, [("failed", QUOTA)] * 4)
    main._run_llm_with_retry(run_fn)  # conftest: no local model available
    assert seen == [None] * 4 and slept == list(LLM_ROUTINE_RETRY_DELAYS_SECONDS)
