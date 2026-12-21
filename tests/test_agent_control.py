"""Agent control plane: PAUSE, approval queue, review tools, the activity
ledger. The queue/review gate must sit BEFORE the first broker mutation —
a queued top-up that cancelled the held position's stop first would leave
it unprotected and never trade."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from bot import control, events, proposals
from bot.db import AgentEvent, Proposal, SessionLocal, Trade
from bot.llm import tools
from bot.llm.tools import ToolError
from tests.conftest import utcnow
from tests.test_tools_trust_boundary import THESIS, buy, sell


def _events(kind):
    with SessionLocal() as s:
        return s.scalars(select(AgentEvent).where(AgentEvent.kind == kind)).all()


def test_pause_blocks_routine_orders_but_not_desk(fake, regime):
    fake.quotes["AAPL"] = 100.0
    control.set_paused(True)
    with control.acting_as("execute"):
        with pytest.raises(ToolError, match="PAUSED"):
            buy()
    assert fake.mutations() == []
    # No source (the Desk's confirmed writes, tests) is not an agent.
    assert buy()["status"] == "submitted"
    assert _events("pause")


def test_pause_blocks_loops_and_stop_changes(fake):
    fake.add_position("AAPL", 10, 100.0)
    control.set_paused(True)
    with control.acting_as("loop:3"):
        with pytest.raises(ToolError, match="PAUSED"):
            tools._h_set_trailing_stop({"symbol": "AAPL", "trail_percent": 0.08})
        with pytest.raises(ToolError, match="PAUSED"):
            sell()
    assert fake.mutations() == []


def test_approve_mode_queues_before_any_broker_mutation(fake, regime):
    # A held position with a live stop: a top-up must not cancel it when queued.
    fake.add_position("AAPL", 10, 100.0)
    fake.add_order("AAPL", "sell", type="trailing_stop", qty=10)
    control.set_approval_mode("execute", "approve")
    with control.acting_as("execute"):
        out = buy()
    assert out["status"] == "queued"
    assert fake.mutations() == []
    assert any(o["side"] == "sell" for o in fake.orders)  # stop untouched
    p = proposals.get(out["proposal_id"])
    assert p["status"] == "pending" and p["source"] == "execute"
    assert p["review"]["post_position_pct"] > 0 and p["review"]["stop_price"] < 100
    assert _events("proposal")


def test_auto_mode_still_submits(fake, regime):
    fake.quotes["MSFT"] = 50.0
    with control.acting_as("execute"):
        assert buy("MSFT")["status"] == "submitted"
    with SessionLocal() as s:
        t = s.scalars(select(Trade)).one()
    assert t.sleeve == "llm"
    assert _events("order")


def test_approval_reruns_caps_and_executes(fake, regime):
    fake.quotes["NVDA"] = 100.0
    control.set_approval_mode("execute", "approve")
    with control.acting_as("execute"):
        pid = buy("NVDA")["proposal_id"]
    out = proposals.approve(pid)
    assert out["result"]["status"] == "submitted"
    assert proposals.get(pid)["status"] == "executed"
    assert any(c[0] == "submit_market" for c in fake.mutations())
    with SessionLocal() as s:
        assert s.scalars(select(Trade)).one().sleeve == "llm"
    with pytest.raises(proposals.ProposalError, match="already executed"):
        proposals.approve(pid)


def test_approval_refused_by_caps_marks_failed(fake, regime):
    fake.quotes["NVDA"] = 100.0
    control.set_approval_mode("execute", "approve")
    with control.acting_as("execute"):
        pid = buy("NVDA")["proposal_id"]
    fake.is_open = False  # market closed by the time the user taps approve
    with pytest.raises(proposals.ProposalError, match="market is closed"):
        proposals.approve(pid)
    assert proposals.get(pid)["status"] == "failed"
    assert fake.mutations() == []


def test_approval_ignores_pause(fake, regime):
    """The user saying yes is not autonomous activity."""
    fake.quotes["NVDA"] = 100.0
    control.set_approval_mode("execute", "approve")
    with control.acting_as("execute"):
        pid = buy("NVDA")["proposal_id"]
    control.set_paused(True)
    assert proposals.approve(pid)["result"]["status"] == "submitted"


def test_decline_and_expiry(fake, regime):
    fake.quotes["NVDA"] = 100.0
    control.set_approval_mode("execute", "approve")
    with control.acting_as("execute"):
        a = buy("NVDA")["proposal_id"]
        b = buy("NVDA", notional=500)["proposal_id"]
    proposals.decline(a, reason="not today")
    assert proposals.get(a)["status"] == "declined"
    with SessionLocal.begin() as s:
        s.get(Proposal, b).expires_at = utcnow() - timedelta(minutes=1)
    assert proposals.expire_stale() == 1
    assert proposals.get(b)["status"] == "expired"
    assert fake.mutations() == []


def test_sell_queue_before_cancel(fake):
    fake.add_position("AAPL", 10, 100.0, price=90.0)
    fake.add_order("AAPL", "sell", type="trailing_stop", qty=10)
    control.set_approval_mode("midday", "approve")
    with control.acting_as("midday"):
        out = sell()
    assert out["status"] == "queued"
    assert fake.mutations() == []
    r = proposals.get(out["proposal_id"])["review"]
    assert r["pnl_usd"] == pytest.approx(-100.0)


def test_review_buy_reports_all_numbers_and_never_mutates(fake, regime):
    fake.quotes["AAPL"] = 100.0
    fake.is_open = False  # reviews work after hours
    out = tools._h_review_buy({"symbol": "AAPL", "notional_usd": 1000, "thesis": THESIS})
    assert out["ok"] is True and out["market_open"] is False
    assert out["pnl_at_stop"] < 0 < out["pnl_at_plus10"]
    blocked = tools._h_review_buy({"symbol": "AAPL", "notional_usd": 50_000, "thesis": THESIS})
    assert blocked["ok"] is False and "cap" in blocked["blocked_by"]
    assert fake.mutations() == []
    assert not _events("order")


def test_queue_allowed_after_hours_but_approval_is_not(fake, regime):
    fake.quotes["NVDA"] = 100.0
    fake.is_open = False
    with control.acting_as("mcp", queue=True):
        pid = buy("NVDA")["proposal_id"]
    with control.acting_as("execute"):  # AUTO routine after hours still refused
        with pytest.raises(ToolError, match="market is closed"):
            buy("NVDA")
    with pytest.raises(proposals.ProposalError, match="market is closed"):
        proposals.approve(pid)
    assert fake.mutations() == []


def test_review_sell(fake):
    fake.add_position("AAPL", 10, 100.0, price=110.0)
    out = tools._h_review_sell({"symbol": "AAPL", "qty": "all", "reason": THESIS})
    assert out["ok"] is True and out["pnl_usd"] == pytest.approx(100.0)
    assert fake.mutations() == []


def test_log_decision_records_checked_event():
    with control.acting_as("midday"):
        tools._h_log_decision({"symbol": "aapl", "action": "hold",
                               "reason": "down 5.8%, cut is 7%; thesis intact"})
    ev = _events("checked")[0]
    assert ev.symbol == "AAPL" and ev.source == "midday"
    with pytest.raises(ToolError):
        tools._h_log_decision({"action": "dance", "reason": "x" * 30})


def test_new_tools_are_routine_scoped():
    assert tools.routine_allows("review_buy", "execute")
    assert not tools.routine_allows("review_buy", "premarket")
    assert tools.routine_allows("review_sell", "midday")
    assert tools.routine_allows("get_recent_news", "flash")
    assert not tools.routine_allows("place_buy", "flash")


def test_events_since_and_mode_validation():
    first = events.record("checked", "execute", "a")
    events.record("checked", "execute", "b")
    assert [e["title"] for e in events.recent(since_id=first)] == ["b"]
    with pytest.raises(ValueError):
        control.set_approval_mode("premarket", "approve")


def test_sleeve_from_source():
    with control.acting_as("loop:7"):
        assert control.sleeve() == "loop"
    with control.acting_as("desk"):
        assert control.sleeve() == "desk"
    with control.acting_as("midday"):
        assert control.sleeve() == "llm"
