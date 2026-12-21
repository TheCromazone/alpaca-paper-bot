"""Core sleeve (bot/core.py): idle cash tracks SPY, picks fund from it, the
LLM can't trade it, and the midday cut no longer depends on the LLM."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from bot import control, core
from bot.config import CORE_SYMBOL, settings
from bot.db import SessionLocal, Trade, set_setting
from bot.llm import tools
from bot.llm.tools import ToolError
from tests.test_tools_trust_boundary import THESIS, buy, sell


@pytest.fixture
def wired(fake, monkeypatch, regime):
    monkeypatch.setattr(core, "AlpacaClient", lambda: fake)
    fake.quotes.update({"AAPL": 100.0, CORE_SYMBOL: 500.0})
    return fake


def _trades():
    with SessionLocal() as s:
        return s.scalars(select(Trade).order_by(Trade.id)).all()


# --- plan(): pure target math -------------------------------------------------

def test_plan_parks_idle_cash_up_to_target_minus_picks():
    # $100k equity, $30k picks, $70k cash, no core → target 88k − 30k = 58k.
    assert core.plan(100_000, 70_000, 0, 30_000, "risk_on") == pytest.approx(58_000)


def test_plan_trims_core_when_picks_grow():
    assert core.plan(100_000, 8_000, 60_000, 40_000, "neutral") == pytest.approx(-12_000)


def test_plan_never_buys_below_the_cash_floor():
    # Target says +20k but only 10k − 8k floor = 2k of cash is free.
    assert core.plan(100_000, 10_000, 38_000, 30_000, None) == pytest.approx(2_000)


def test_plan_restores_a_breached_cash_floor():
    # Core at target but cash 5k (< 8k floor): sell 3k of core.
    assert core.plan(100_000, 5_000, 58_000, 30_000, None) == pytest.approx(-3_000)


def test_plan_deadband_and_risk_off():
    assert core.plan(100_000, 12_500, 57_500, 30_000, None) == 0.0  # 500 < 1% band
    # risk_off halves the core target: 0.5 × 58k = 29k, core holds 58k → sell 29k.
    assert core.plan(100_000, 12_000, 58_000, 30_000, "risk_off") == pytest.approx(-29_000)


# --- rebalance() ----------------------------------------------------------------

def test_rebalance_buys_core_with_idle_cash(wired):
    wired.cash, wired.equity = 70_000, 100_000
    wired.add_position("AAPL", 300, 100)  # $30k picks
    out = core.rebalance()
    assert out["status"] == "submitted" and out["side"] == "buy"
    sym, qty, side = wired.mutations()[0][1:]
    assert (sym, side) == (CORE_SYMBOL, "buy") and qty == pytest.approx(116, abs=0.01)
    t = _trades()[-1]
    assert t.sleeve == "core" and t.ticker == CORE_SYMBOL


@pytest.mark.parametrize("setup, status", [
    (lambda f: set_setting(core.ENABLED_KEY, "0"), "disabled"),
    (lambda f: control.set_paused(True), "paused"),
    (lambda f: setattr(f, "is_open", False), "market_closed"),
    (lambda f: f.add_order("AAPL", "buy"), "pick_order_working"),
])
def test_rebalance_stands_down(wired, setup, status):
    wired.cash = 70_000
    setup(wired)
    assert core.rebalance()["status"] == status
    assert wired.mutations() == []


def test_rebalance_dry_run_touches_nothing(wired, monkeypatch):
    monkeypatch.setattr(settings, "dry_run", True)
    wired.cash = 70_000
    assert core.rebalance()["status"] == "dry_run"
    assert wired.mutations() == [] and _trades() == []


# --- place_buy / place_sell with a core ------------------------------------------

def test_pick_buy_is_funded_by_selling_core(wired):
    # 9k cash, 81k in core: a 5k buy would leave 4k (< 8k floor) without core.
    wired.cash, wired.equity = 9_000, 100_000
    wired.add_position(CORE_SYMBOL, 162, 500)
    with control.acting_as("execute"):
        out = buy(notional=5_000)
    assert out["status"] == "submitted"
    calls = [c for c in wired.mutations() if c[0] == "submit_market"]
    assert calls[0][1] == CORE_SYMBOL and calls[0][3] == "sell"
    assert calls[0][2] * 500 == pytest.approx(4_000, abs=1)  # 5k − (9k − 8k)
    assert calls[1][1:] == ("AAPL", 50.0, "buy")


def test_core_is_not_a_position_the_pick_caps_meter(wired):
    # 87.5% of equity in SPY: counted as a position, a 5k pick would read as
    # 92.5% gross (> 90% cap). As cash-equivalent it is fine.
    wired.cash, wired.equity = 12_500, 100_000
    wired.add_position(CORE_SYMBOL, 175, 500)
    with control.acting_as("execute"):
        assert buy(notional=5_000)["status"] == "submitted"


@pytest.mark.parametrize("level, held_usd, ok", [
    (0, 36_000, True),    # 36k + 4k = 40% of 100k — exactly the neutral budget
    (0, 37_000, False),   # 41% > 40%
    (2, 56_000, True),    # aggressive: 60%
    (2, 57_000, False),
    (-2, 18_500, False),  # defensive: 20% (18.5k + 2k)
])
def test_pick_budget_bounds_how_much_of_the_book_picks_displace(wired, level, held_usd, ok):
    # 2026-10-19 → 10-26 at dial +2 the picks went 53% → 75% of equity, each
    # funded by selling the SPY core, with no measured pick edge.
    set_setting("risk_appetite", str(level))
    wired.cash, wired.equity = 100_000 - held_usd, 100_000
    wired.add_position("XYZ", held_usd / 100, 100)        # unmapped: no sector cap
    with control.acting_as("execute"):
        if ok:
            assert buy(notional=4_000 if level != -2 else 2_000)["status"] == "submitted"
        else:
            with pytest.raises(ToolError, match="pick budget"):
                buy(notional=4_000 if level != -2 else 2_000)
            assert wired.mutations() == []


def test_pick_budget_off_with_the_core(wired):
    # Core switched off = the pre-core book (idle cash): no budget either.
    set_setting(core.ENABLED_KEY, "0")
    wired.cash, wired.equity = 63_000, 100_000
    wired.add_position("XYZ", 370, 100)
    with control.acting_as("execute"):
        assert buy(notional=4_000)["status"] == "submitted"


@pytest.mark.parametrize("aapl_filling, ok", [(False, True), (True, False)])
def test_pick_budget_counts_unfilled_buys_and_spares_the_core(wired, aapl_filling, ok):
    wired.cash, wired.equity = 19_000, 100_000
    wired.quotes["NVDA"] = 100.0
    wired.add_position(CORE_SYMBOL, 100, 500)            # 50k core: never a pick
    wired.add_position("XYZ", 310, 100)                  # 31k picks (unmapped sector)
    if aapl_filling:
        wired.add_order("AAPL", "buy", qty=50)           # 5k AAPL from the same turn
    with control.acting_as("execute"):                   # 31 + 5 = 36k ok; + 5k filling = 41k
        if ok:
            assert buy(symbol="NVDA", notional=5_000)["status"] == "submitted"
        else:
            with pytest.raises(ToolError, match="pick budget"):
                buy(symbol="NVDA", notional=5_000)


def test_review_reports_core_funding_without_trading(wired):
    wired.cash, wired.equity = 9_000, 100_000
    wired.add_position(CORE_SYMBOL, 162, 500)
    with control.acting_as("execute", review=True):
        out = buy(notional=5_000)
    assert out["status"] == "would_place" and out["funded_from_core_usd"] == pytest.approx(4_000)
    assert wired.mutations() == []


def test_agents_cannot_trade_the_core(wired):
    wired.add_position(CORE_SYMBOL, 10, 500)
    with control.acting_as("execute"), pytest.raises(ToolError, match="core sleeve"):
        buy(symbol=CORE_SYMBOL, notional=1_000)
    with control.acting_as("midday"), pytest.raises(ToolError, match="core sleeve"):
        sell(symbol=CORE_SYMBOL)
    # A broker stop on a whole-share core would sell the whole benchmark.
    with control.acting_as("midday"), pytest.raises(ToolError, match="core sleeve"):
        tools._h_set_trailing_stop({"symbol": CORE_SYMBOL, "trail_percent": 0.03})
    assert wired.mutations() == []


def test_core_buy_does_not_use_a_fresh_name_slot(wired):
    with SessionLocal.begin() as s:
        s.add(Trade(ticker=CORE_SYMBOL, side="buy", qty=1, price=500, notional=500,
                    status="filled", dry_run=False, sleeve="core"))
    assert CORE_SYMBOL not in tools._buys_today()[1]


def test_rebalance_with_no_core_and_cash_below_floor_does_not_crash(wired):
    # Picks rallied the cash under the 8% floor; there is no core to sell.
    wired.cash, wired.equity = 5_000, 100_000
    wired.add_position("AAPL", 950, 100)
    assert core.rebalance()["status"] == "in_band"
    assert wired.mutations() == []


# --- cut_losers(): the deterministic midday cut -----------------------------------

def test_cut_backstop_sells_picks_past_the_cut_and_skips_the_core(wired):
    wired.add_position("AAPL", 10, 100, price=85)        # −15% ≥ neutral 7% cut
    wired.add_position("MSFT", 10, 100, price=97)        # −3%, keep
    wired.add_position(CORE_SYMBOL, 10, 500, price=400)  # core never cut
    out = core.cut_losers()
    assert [o["symbol"] for o in out] == ["AAPL"]
    assert [c[1:] for c in wired.mutations()] == [("AAPL", 10, "sell")]
    assert _trades()[-1].sleeve == "synthetic"


def test_cut_backstop_runs_while_paused(wired):
    control.set_paused(True)
    wired.add_position("AAPL", 10, 100, price=85)
    assert core.cut_losers()[0]["status"] == "submitted"


def test_thesis_fixture_still_valid():
    assert len(THESIS) >= 120
