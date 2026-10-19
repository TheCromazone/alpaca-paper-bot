"""Agent control plane: PAUSE, per-routine approval mode, and who is acting.

State lives in ``bot_settings`` (never process memory): routines run in the
scheduler process *and* in the API process (the Desk's run_routine thread),
and a flag held by one would not stop the other.

``current_source`` is a contextvar set by whoever drives the tool handlers —
the runner (routine name), the Loop evaluator (``loop:<id>``), a proposal
approval (``proposal:<id>``), the MCP server (``mcp``). Handlers never take
the caller as an argument; they ask this module.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from bot.db import get_setting, set_setting

PAUSE_KEY = "agent_paused"
MODE_KEY = "approval_mode:{}"
QUEUEABLE_ROUTINES = ("execute", "midday")
MODES = ("auto", "approve")

_source: ContextVar[str | None] = ContextVar("agent_source", default=None)
# True/False forces queue-vs-submit (Loops, MCP); None = read the routine's mode.
_queue: ContextVar[bool | None] = ContextVar("agent_queue", default=None)
# Set while an approved proposal re-runs its handler: skip queueing.
_bypass: ContextVar[bool] = ContextVar("agent_bypass", default=False)
# Set by review_buy/review_sell: run every check, stop before the broker.
_review: ContextVar[bool] = ContextVar("agent_review", default=False)


@contextmanager
def acting_as(source: str | None, *, queue: bool | None = None,
              bypass: bool = False, review: bool = False) -> Iterator[None]:
    tokens = (_source.set(source), _queue.set(queue), _bypass.set(bypass), _review.set(review))
    try:
        yield
    finally:
        for var, tok in zip((_source, _queue, _bypass, _review), tokens):
            var.reset(tok)


def current_source() -> str | None:
    return _source.get()


def reviewing() -> bool:
    return _review.get()


def is_agent_source(src: str | None = None) -> bool:
    """Autonomous callers PAUSE applies to. None (tests, the Desk's
    confirm-gated writes, the user's manual ticket) and approved proposals
    (the user just said yes) are not agents, and neither are the
    deterministic exits (``synthetic``: stops, the midday-cut backstop) —
    PAUSE never blocks an order that only reduces risk."""
    src = _source.get() if src is None else src
    if not src or _bypass.get():
        return False
    return not (src in ("desk", "user", "synthetic") or src.startswith("proposal:"))


def is_paused() -> bool:
    return (get_setting(PAUSE_KEY, "0") or "0") == "1"


def set_paused(paused: bool, *, by: str = "user", reason: str = "") -> dict:
    from bot import events
    was = is_paused()
    set_setting(PAUSE_KEY, "1" if paused else "0")
    if was != paused:
        events.record(
            "pause" if paused else "resume", by,
            "Agent PAUSED — no autonomous orders" if paused else "Agent resumed",
            detail=reason or None, severity=2 if paused else 0,
        )
    return state()


def approval_mode(routine: str) -> str:
    mode = get_setting(MODE_KEY.format(routine), "auto") or "auto"
    return mode if mode in MODES else "auto"


def set_approval_mode(routine: str, mode: str, *, by: str = "user") -> dict:
    from bot import events
    if routine not in QUEUEABLE_ROUTINES:
        raise ValueError(f"routine must be one of {QUEUEABLE_ROUTINES}")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if approval_mode(routine) != mode:
        set_setting(MODE_KEY.format(routine), mode)
        events.record("mode", by, f"{routine} → {mode.upper()}",
                      detail="orders queue for your approval" if mode == "approve"
                      else "orders submit within the caps")
    return state()


def wants_queue() -> bool:
    """Should an order handler park this call as a proposal instead of
    submitting it?"""
    if _bypass.get():
        return False
    forced = _queue.get()
    if forced is not None:
        return forced
    src = _source.get()
    return src in QUEUEABLE_ROUTINES and approval_mode(src) == "approve"


def sleeve() -> str:
    """Virtual sub-account an order belongs to, from who placed it."""
    src = _source.get() or "desk"
    if src.startswith("proposal:"):
        from bot.proposals import source_of
        src = source_of(int(src.split(":", 1)[1])) or "llm"
    if src.startswith("loop:"):
        return "loop"
    if src in ("desk", "user", "mcp", "synthetic", "quant"):
        return src
    return "llm"


def state() -> dict:
    return {
        "paused": is_paused(),
        "modes": {r: approval_mode(r) for r in QUEUEABLE_ROUTINES},
    }
