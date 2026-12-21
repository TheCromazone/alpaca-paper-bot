"""Core sleeve — the deterministic half of the book.

The LLM only buys named catalysts, so from June to October 2026 the account
averaged 60–70% cash and captured about a third of SPY's moves (60 days to
2026-10-16: bot −2.4% vs SPY +3.4%). The core parks everything the picks
(LLM / Loop / Desk) don't use in the benchmark, so the account is roughly
"SPY + (picks − SPY)" instead of "35% SPY + 65% cash":

- ``rebalance()`` — scheduled a few times a session: tops the core up to
  ``CORE_TARGET_INVESTED_PCT`` of equity minus the picks, or trims it back,
  with a deadband so it never churns. risk_off halves the target.
- ``fund()`` — ``place_buy`` sells core to raise the cash a pick needs, so
  picks keep first claim on capital and the 8% cash floor still holds.
- ``cut_losers()`` — deterministic backstop for the midday cut (dial-scaled,
  % below cost). It used to be prompt-only, so a failed midday routine
  skipped the exit rule entirely (six failures in Oct 2026).

The core is exempt from the picks' caps (size, sector, position count),
from trailing stops, and from the LLM's sell tool; PAUSE stops rebalancing.
"""
from __future__ import annotations

import math

from loguru import logger

from bot import control, events
from bot.alpaca_client import AlpacaClient, cancel_and_wait
from bot.config import (
    CORE_DEADBAND_PCT,
    CORE_RISK_OFF_MULT,
    CORE_SYMBOL,
    CORE_TARGET_INVESTED_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
    settings,
)
from bot.db import Decision, SessionLocal, Trade, get_setting

ENABLED_KEY = "core_sleeve_enabled"
_MIN_TRADE_USD = 100.0


def enabled() -> bool:
    return (get_setting(ENABLED_KEY, "1") or "1") != "0"


def is_core(symbol: str | None) -> bool:
    return (symbol or "").upper() == CORE_SYMBOL


def target_value(equity: float, picks_mv: float, regime: str | None) -> float:
    """Dollar target for the core: the invested target minus the picks."""
    room = max(0.0, equity * CORE_TARGET_INVESTED_PCT - picks_mv)
    return room * (CORE_RISK_OFF_MULT if regime == "risk_off" else 1.0)


def plan(equity: float, cash: float, core_mv: float, picks_mv: float,
         regime: str | None) -> float:
    """Signed dollars to trade in the core (+ buy / − sell), 0 inside the
    deadband. Capped by the cash above the 8% floor both ways: a buy never
    spends below it, and cash already under it (two same-turn picks each
    funded off the same stale cash read) is restored by selling core.
    Pure — unit-tested."""
    diff = target_value(equity, picks_mv, regime) - core_mv
    diff = min(diff, cash - equity * LLM_MIN_CASH_RESERVE_PCT)
    band = max(_MIN_TRADE_USD, equity * CORE_DEADBAND_PCT)
    return diff if abs(diff) >= band else 0.0


def _submit(c: AlpacaClient, side: str, qty: float, price: float, reason: str) -> dict:
    """One core order + its Trade/Decision rows, trade-log line and event."""
    notional = qty * price
    if settings.dry_run:
        # ponytail: dry-run logs only; a dry_run Trade row per rebalance would
        # repeat forever because the position never materializes.
        logger.info("core (dry run): would {} {} {} (~${:,.0f})", side, qty, CORE_SYMBOL, notional)
        return {"status": "dry_run", "side": side, "qty": qty, "notional": round(notional, 2)}
    # Wash-trade guard: no opposite (or stale) core order may be working.
    cancel_and_wait(c, [o for o in c.open_orders() if is_core(o.get("symbol"))])
    order_id = c.submit_market(CORE_SYMBOL, qty, side)
    with SessionLocal.begin() as s:
        trade = Trade(ticker=CORE_SYMBOL, side=side, qty=qty, price=price, notional=notional,
                      status="submitted", alpaca_order_id=order_id, dry_run=False, sleeve="core")
        s.add(trade)
        s.flush()
        s.add(Decision(ticker=CORE_SYMBOL, action=side, composite_score=0.0,
                       score_breakdown={"kind": "core_sleeve"}, reason=reason,
                       dry_run=False, trade_id=trade.id))
        trade_id = trade.id
    from bot.llm.tools import _append_trade_log  # lazy: tools imports this module
    _append_trade_log(f"- CORE {side.upper():4s} {CORE_SYMBOL:6s} qty={qty:>10.4f} @ ~${price:>8.2f} "
                      f"notional=${notional:>8.2f} reason: {reason}")
    events.record("order", "core", f"CORE {side.upper()} {CORE_SYMBOL} ${notional:,.0f}",
                  symbol=CORE_SYMBOL, detail=reason, severity=1, ref=trade_id,
                  payload={"order_id": order_id, "qty": qty, "est_price": price})
    return {"status": "submitted", "side": side, "qty": qty, "notional": round(notional, 2),
            "order_id": order_id}


def fund(c: AlpacaClient, usd: float, for_symbol: str) -> float:
    """Sell enough core to free ``usd`` of cash for a pick. Returns the
    dollars raised (0 with no core). Raises on a broker error so the caller
    refuses the buy rather than breach the cash floor."""
    if usd <= 0:
        return 0.0
    core = next((p for p in c.positions() if is_core(p.symbol)), None)
    if core is None or core.qty <= 0 or core.market_price <= 0:
        return 0.0
    qty = min(float(core.qty), math.ceil(usd / core.market_price * 1e4) / 1e4)
    _submit(c, "sell", qty, core.market_price,
            f"core sleeve: freed ${qty * core.market_price:,.0f} of cash to fund a {for_symbol} buy")
    return qty * core.market_price


def rebalance() -> dict:
    """Move the core toward target. Skips when disabled, PAUSED, the market
    is closed, or a pick's buy order is still working (its cash isn't spent
    yet, so the book would read too rich)."""
    if not enabled():
        return {"status": "disabled"}
    if control.is_paused():
        return {"status": "paused"}
    c = AlpacaClient()
    if not c.market_is_open():
        return {"status": "market_closed"}
    if any((o.get("side") or "").lower() == "buy" and not is_core(o.get("symbol"))
           for o in c.open_orders()):
        return {"status": "pick_order_working"}
    acct = c.account()
    positions = c.positions()
    core = next((p for p in positions if is_core(p.symbol)), None)
    core_mv = float(core.market_value) if core else 0.0
    picks_mv = sum(float(p.market_value) for p in positions if not is_core(p.symbol))
    from bot.llm.tools import _current_regime_label
    regime = _current_regime_label()
    usd = plan(acct.equity, acct.cash, core_mv, picks_mv, regime)
    state = {"equity": round(acct.equity, 2), "cash": round(acct.cash, 2),
             "core_mv": round(core_mv, 2), "picks_mv": round(picks_mv, 2), "regime": regime,
             "target": round(target_value(acct.equity, picks_mv, regime), 2)}
    if not usd:
        return {"status": "in_band", **state}
    price = (core.market_price if core else 0.0) or c.latest_quotes([CORE_SYMBOL]).get(CORE_SYMBOL)
    if not price:
        return {"status": "no_quote", **state}
    qty = math.floor(abs(usd) / price * 1e4) / 1e4
    if usd < 0:  # a breached cash floor with no core to sell is a no-op
        qty = min(qty, float(core.qty)) if core else 0.0
    if qty <= 0:
        return {"status": "in_band", **state}
    side = "buy" if usd > 0 else "sell"
    reason = (f"core sleeve rebalance: {side} ${qty * price:,.0f} {CORE_SYMBOL} toward target "
              f"${state['target']:,.0f} (core ${core_mv:,.0f}, picks ${picks_mv:,.0f}, "
              f"equity ${acct.equity:,.0f}, regime {regime or 'n/a'})")
    return {**_submit(c, side, qty, price, reason), **state}


def cut_losers() -> list[dict]:
    """Sell every pick still at or past the dial's midday cut line. Runs
    after the midday routine (and its retries) so the LLM gets first say;
    goes through place_sell, so DRY_RUN, pre-cancels and logging all apply.
    Not blocked by PAUSE — it is an exit that protects capital."""
    from bot.llm import tools
    from bot.risk import appetite_profile
    cut = appetite_profile()["midday_cut_pct"]
    out: list[dict] = []
    for p in tools._portfolio_snapshot()["positions"]:
        cost, last = p.get("avg_cost") or 0.0, p.get("market_price") or 0.0
        if is_core(p["ticker"]) or cost <= 0 or last <= 0 or last > cost * (1 - cut):
            continue
        reason = (f"Deterministic midday cut: {p['ticker']} at ${last:.2f} is "
                  f"{(1 - last / cost) * 100:.1f}% below avg cost ${cost:.2f}, past the "
                  f"{cut:.0%} cut line, and the midday routine left it open. Rule exit, not a view.")
        with control.acting_as("synthetic"):
            try:
                res = tools._h_place_sell({"symbol": p["ticker"], "qty": "all", "reason": reason})
            except tools.ToolError as exc:
                res = {"error": str(exc)}
        logger.warning("midday cut backstop {}: {}", p["ticker"], res)
        out.append({"symbol": p["ticker"], **res})
    return out
