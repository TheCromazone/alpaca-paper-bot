"""Performance analytics — read-only computations over the trading DB.

Shared by the API (``/performance/*``) and the LLM tool layer
(``get_performance_stats``) so the dashboard, the API, and the weekly_review
routine all derive the same numbers from one place.

Two views:

* ``benchmark_since_inception`` — bot total return vs SPY total return + alpha,
  from the ``PortfolioSnapshot`` equity series (every row carries ``spy_close``).
  This is the project's headline KPI: did the bot beat the market.
* ``realized_performance`` — FIFO-matched realized P&L on closed / trimmed lots,
  with hit rate, profit factor, avg win/loss, and best/worst trade. Each closing
  lot is paired with its entry thesis and exit reason so the weekly_review can
  see which theses actually worked.

Everything here is strictly read-only — no Alpaca calls, no order placement.
The functions take an open SQLAlchemy session so callers control the lifecycle.
"""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import asc, desc, or_, select
from sqlalchemy.orm import Session, selectinload

from bot.db import PortfolioSnapshot, Signal, Trade


def despike_equity(rows: list) -> list:
    """Drop transient equity glitches from a snapshot series.

    Jul-7-2026: Alpaca's account endpoint reported cash-only equity
    (~$34.6k vs ~$54.5k real) for ~5 hours before recovering — the sync job
    faithfully wrote the garbage. With 5%-position caps a real ±20% move in
    one 15-min sync interval is impossible, so: a run that deviates >20%
    from the last accepted level AND later returns to within 10% of it is a
    data glitch and gets dropped. A move that never comes back is treated as
    real and kept. Raw rows stay untouched in the DB. Shared by the API's
    ``/portfolio/history`` and the chat agent's equity tools."""
    out: list = []
    last_good: float | None = None
    i, n = 0, len(rows)
    while i < n:
        eq = rows[i].equity
        if last_good is None or not last_good or abs(eq / last_good - 1) <= 0.20:
            out.append(rows[i])
            last_good = eq
            i += 1
            continue
        j = i
        while j < n and abs(rows[j].equity / last_good - 1) > 0.10:
            j += 1
        if j < n:
            i = j  # glitch run — skip it entirely
        else:
            out.append(rows[i])  # sustained move — real, keep
            last_good = eq
            i += 1
    return out


def _aware(dt: datetime | None) -> datetime | None:
    """Coerce a possibly tz-naive datetime (SQLite strips tz) to UTC-aware."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def benchmark_since_inception(
    session: Session, *, since: datetime | None = None
) -> dict[str, Any]:
    """Bot total return vs SPY total return since the first snapshot.

    Returns a dict with inception/latest timestamps, both returns in percent,
    and ``alpha_pct`` (bot − spy, in percentage points). ``available`` is False
    when there aren't yet two snapshots to compare.
    """
    q = select(PortfolioSnapshot)
    if since is not None:
        q = q.where(PortfolioSnapshot.at >= since)
    first = session.scalars(q.order_by(asc(PortfolioSnapshot.at)).limit(1)).first()
    last = session.scalars(q.order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
    if first is None or first.id == last.id:
        return {"available": False, "note": "need ≥2 snapshots to compute a return"}

    bot_return_pct = (
        (last.equity / first.equity - 1.0) * 100.0 if first.equity else 0.0
    )
    spy_return_pct: float | None = None
    if first.spy_close and last.spy_close:
        spy_return_pct = (last.spy_close / first.spy_close - 1.0) * 100.0
    alpha_pct = (
        bot_return_pct - spy_return_pct if spy_return_pct is not None else None
    )
    return {
        "available": True,
        "inception_at": _aware(first.at).isoformat() if first.at else None,
        "as_of": _aware(last.at).isoformat() if last.at else None,
        "start_equity": round(first.equity, 2),
        "equity": round(last.equity, 2),
        "bot_return_pct": round(bot_return_pct, 2),
        "spy_return_pct": round(spy_return_pct, 2) if spy_return_pct is not None else None,
        "alpha_pct": round(alpha_pct, 2) if alpha_pct is not None else None,
        "beating_market": (alpha_pct is not None and alpha_pct > 0),
    }


def risk_stats(equity: list[float], spy: list[float]) -> dict[str, Any]:
    """Risk-adjusted scorecard vs SPY from aligned daily closes (oldest
    first). Metric set from ai-hedge-fund / Vibe-Trading backtest metrics:
    Sharpe & Sortino (rf = 0, √252), max drawdown, Calmar, CAPM beta and
    annualized alpha, tracking error and information ratio. Pure."""
    import math
    n = min(len(equity), len(spy))
    if n < 21:
        return {"available": False, "note": f"need ≥21 daily closes, have {n}"}
    rb = [equity[i] / equity[i - 1] - 1 for i in range(1, n)]
    rm = [spy[i] / spy[i - 1] - 1 for i in range(1, n)]
    k = len(rb)
    mean = lambda xs: sum(xs) / len(xs)  # noqa: E731
    mb, mm = mean(rb), mean(rm)
    sd = lambda xs, m: math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))  # noqa: E731
    sb = sd(rb, mb)
    down = math.sqrt(mean([min(x, 0.0) ** 2 for x in rb]))
    var_m = sd(rm, mm) ** 2
    beta = (sum((a - mb) * (b - mm) for a, b in zip(rb, rm)) / (k - 1)) / var_m if var_m else None
    active = [a - b for a, b in zip(rb, rm)]
    te = sd(active, mean(active))
    peak, mdd, mdd_i = equity[0], 0.0, 0
    for i, e in enumerate(equity[:n]):
        peak = max(peak, e)
        if peak and e / peak - 1 < mdd:
            mdd, mdd_i = e / peak - 1, i
    total_b, total_m = equity[n - 1] / equity[0] - 1, spy[n - 1] / spy[0] - 1
    ann_b = (1 + total_b) ** (252 / k) - 1
    r4 = lambda v: None if v is None else round(v, 4)  # noqa: E731
    return {
        "available": True, "days": k,
        "total_return": r4(total_b), "spy_total_return": r4(total_m),
        "excess_return": r4(total_b - total_m), "ann_return": r4(ann_b),
        "ann_vol": r4(sb * math.sqrt(252)),
        "sharpe": r4(mb / sb * math.sqrt(252)) if sb else None,
        "sortino": r4(mb / down * math.sqrt(252)) if down else None,
        "max_drawdown": r4(mdd), "max_drawdown_index": mdd_i,
        "calmar": r4(ann_b / abs(mdd)) if mdd else None,
        "beta": r4(beta),
        "alpha_ann": r4((mb - beta * mm) * 252) if beta is not None else None,
        "tracking_error": r4(te * math.sqrt(252)),
        "information_ratio": r4(mean(active) / te * math.sqrt(252)) if te else None,
    }


def spy_bar_closes(session: Session) -> dict:
    """{date: SPY's daily close} from price_history — the benchmark for every
    finished session. Snapshots also carry a SPY mark, but until 2026-11-09 it
    was an IEX quote midpoint: against these closes it was >0.25% off on 31 of
    134 days (worst 3.75%, one-sided quotes around the bell), so SPY's daily
    return was wrong by 0.5pp on average. That halved the measured beta
    (0.22 vs 0.54 over 90d) and doubled the tracking error. Daily readers take
    ``bars.get(day, snapshot_mark)``: the mark only stands in for a day whose
    bar isn't in yet (today, before the 16:30 ET refresh)."""
    from bot.db import PriceHistory
    return {
        td.date(): float(c)
        for td, c in session.execute(
            select(PriceHistory.trade_date, PriceHistory.close).where(PriceHistory.ticker == "SPY")
        ) if c
    }


def buys_by_day(session: Session, since: datetime) -> dict[tuple, tuple[float, float]]:
    """{(ticker, New York date): (shares, average fill)} for real filled buys."""
    from zoneinfo import ZoneInfo
    ny, tot = ZoneInfo("America/New_York"), defaultdict(lambda: [0.0, 0.0])
    for t, at, qty, price in session.execute(
        select(Trade.ticker, Trade.filled_at, Trade.qty, Trade.price)
        .where(Trade.side == "buy", Trade.status == "filled", Trade.dry_run.is_(False), Trade.filled_at >= since)
    ):
        lot = tot[t, _aware(at).astimezone(ny).date()]
        lot[0] += qty
        lot[1] += qty * price
    return {k: (q, cost / q) for k, (q, cost) in tot.items() if q > 0}


def bought_today(session: Session) -> dict[str, dict[str, float]]:
    """Today's (New York) buy fills per ticker, for the dashboard's day P&L."""
    from zoneinfo import ZoneInfo
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    return {t: {"qty": q, "avg": avg} for (t, d), (q, avg) in buys_by_day(session, now - timedelta(days=2)).items()
            if d == today}


def day_pnl(qty: float, price: float, prev_close: float, bought: tuple[float, float] | None = None) -> float:
    """A position's P&L for the session. Shares held overnight move from the
    prior close, shares bought that day from their fill. Pricing all of them
    from the prior close overstated 2026-12-21 by $44 (19.25 SPY bought at
    729.58 against a 727.31 close), so PORT read +$188 and equity +$143."""
    q, fill = bought or (0.0, prev_close)
    return (price - prev_close) * qty - (fill - prev_close) * min(q, qty)


def daily_equity_vs_spy(session: Session, *, days: int | None = None,
                        since: datetime | None = None) -> list[tuple]:
    """[(ny_date, equity, spy_close)] — the last despiked snapshot of each New
    York weekday, benchmarked on SPY's daily close (``spy_bar_closes``)."""
    from zoneinfo import ZoneInfo
    bars = spy_bar_closes(session)
    q = select(PortfolioSnapshot).order_by(asc(PortfolioSnapshot.at))
    if days:
        q = q.where(PortfolioSnapshot.at >= datetime.now(timezone.utc) - timedelta(days=days))
    if since:
        q = q.where(PortfolioSnapshot.at >= since)
    by_day: dict = {}
    ny = ZoneInfo("America/New_York")
    for r in despike_equity(session.scalars(q).all()):
        d = _aware(r.at).astimezone(ny).date()
        mark = bars.get(d) or r.spy_close
        if mark and r.equity and d.weekday() < 5:  # weekend rows would dilute vol
            by_day[d] = (r.equity, mark)
    return [(d, e, m) for d, (e, m) in sorted(by_day.items())]


def risk_adjusted(session: Session, *, days: int | None = None,
                  since: datetime | None = None) -> dict[str, Any]:
    """``risk_stats`` over the account's daily equity vs SPY."""
    rows = daily_equity_vs_spy(session, days=days, since=since)
    out = risk_stats([e for _, e, _ in rows], [m for _, _, m in rows])
    if out.get("available"):
        out["since"] = rows[0][0].isoformat()
        out["max_drawdown_date"] = rows[out.pop("max_drawdown_index")][0].isoformat()
    return out


def _fifo_closed_lots(
    session: Session, *, since: datetime | None = None
) -> list[dict[str, Any]]:
    """Walk every trade chronologically and FIFO-match sells against buy lots.

    Returns the chronological list of closed-lot dicts. Shared by
    ``realized_performance`` (aggregate stats) and ``signal_attribution``
    (per-signal-kind rollup) so both derive from one matching pass.
    """
    # Simulated and never-filled orders are not realized P&L. dry_run rows
    # come from smoke tests; 'canceled' is stamped by the sync job's fill
    # reconciliation when Alpaca reports a terminal no-fill state. Rows the
    # reconciler hasn't seen yet remain 'submitted' and still count, as before.
    q = (
        select(Trade)
        .options(selectinload(Trade.decisions))  # else one query per trade
        .where(Trade.dry_run == False)  # noqa: E712 — SQLAlchemy comparison
        .where(or_(Trade.status.is_(None),
                   Trade.status.notin_(("canceled", "rejected"))))
        .order_by(asc(Trade.submitted_at))
    )
    if since is not None:
        q = q.where(Trade.submitted_at >= since)
    trades = session.scalars(q).all()

    lots: dict[str, deque] = defaultdict(deque)  # ticker -> deque[[qty, price, thesis, at]]
    closed: list[dict[str, Any]] = []

    for t in trades:
        decision = next((d for d in t.decisions), None)
        reason = decision.reason if decision else None
        if t.side == "buy":
            lots[t.ticker].append([t.qty, t.price, reason, _aware(t.submitted_at)])
        elif t.side == "sell":
            remaining = t.qty
            while remaining > 1e-6 and lots[t.ticker]:
                lot = lots[t.ticker][0]
                take = min(remaining, lot[0])
                pnl = (t.price - lot[1]) * take
                pnl_pct = (t.price / lot[1] - 1.0) * 100.0 if lot[1] else 0.0
                closed.append({
                    "ticker": t.ticker,
                    "qty": round(take, 4),
                    "entry_price": round(lot[1], 2),
                    "exit_price": round(t.price, 2),
                    "entry_at": lot[3].isoformat() if lot[3] else None,
                    "exit_at": _aware(t.submitted_at).isoformat() if t.submitted_at else None,
                    "pnl": round(pnl, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "entry_thesis": lot[2],
                    "exit_reason": reason,
                    # tz-aware datetime for in-module consumers (attribution
                    # windowing). Underscore-prefixed keys are stripped before
                    # lots are surfaced through realized_performance.
                    "_entry_dt": lot[3],
                })
                lot[0] -= take
                remaining -= take
                if lot[0] <= 1e-6:
                    lots[t.ticker].popleft()
    return closed


def realized_performance(
    session: Session, *, since: datetime | None = None, recent_limit: int = 20
) -> dict[str, Any]:
    """FIFO-matched realized P&L on closed / trimmed lots.

    Walks every trade chronologically, building a FIFO queue of open buy lots
    per ticker. Each sell consumes lots oldest-first and books realized P&L,
    pairing the closing lot with its entry thesis and the sell's exit reason.

    Returns aggregate stats plus the ``recent_limit`` most recent closed lots.
    Unrealized P&L on still-open lots is intentionally excluded — that's what
    the benchmark / live portfolio view is for.
    """
    closed = [
        {k: v for k, v in lot.items() if not k.startswith("_")}
        for lot in _fifo_closed_lots(session, since=since)
    ]

    wins = [c for c in closed if c["pnl"] > 0]
    losses = [c for c in closed if c["pnl"] <= 0]
    gross_profit = sum(c["pnl"] for c in wins)
    gross_loss = sum(c["pnl"] for c in losses)  # ≤ 0
    realized_pnl = gross_profit + gross_loss
    n = len(closed)

    best = max(closed, key=lambda c: c["pnl"], default=None)
    worst = min(closed, key=lambda c: c["pnl"], default=None)

    return {
        "closed_lots": n,
        "wins": len(wins),
        "losses": len(losses),
        "hit_rate_pct": round(100.0 * len(wins) / n, 1) if n else 0.0,
        "realized_pnl": round(realized_pnl, 2),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        # profit factor = gross profit / |gross loss|; None when no losses yet.
        "profit_factor": round(gross_profit / abs(gross_loss), 2) if gross_loss < 0 else None,
        "avg_win": round(gross_profit / len(wins), 2) if wins else 0.0,
        "avg_loss": round(gross_loss / len(losses), 2) if losses else 0.0,
        # Percentage-return views of the same (additive fields — the dashboard
        # types depend on the dollar fields above; never rename/remove those).
        "avg_win_pct": round(sum(c["pnl_pct"] for c in wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_pct": round(sum(c["pnl_pct"] for c in losses) / len(losses), 2) if losses else 0.0,
        "best_trade": best,
        "worst_trade": worst,
        "recent": list(reversed(closed[-recent_limit:])),
    }


def signal_attribution(
    session: Session,
    *,
    since: datetime | None = None,
    lookback_days: int = 14,
) -> dict[str, dict[str, Any]]:
    """Per-signal-kind attribution of realized P&L (best-effort co-occurrence).

    Theses aren't machine-linked to signals, so we approximate: for each
    FIFO-closed lot, find the distinct ``Signal.kind`` values (politician /
    investor / …) recorded on that ticker in the ``lookback_days`` window
    *before* the lot's entry. Each kind found shares full credit for the lot
    (a lot backed by both a politician and a 13F signal counts in both
    buckets); lots with no matching signal land in ``"unattributed"``.

    Returns ``{kind: {lots, wins, pnl, hit_rate_pct}}``. Co-occurrence, not
    causation — read it as "how do trades near signal-flow perform", nothing
    stronger.
    """
    closed = _fifo_closed_lots(session, since=since)
    signals: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    for ticker, kind, as_of in session.execute(
        select(Signal.ticker, Signal.kind, Signal.as_of)
        .where(Signal.ticker.in_({lot["ticker"] for lot in closed}))
    ):
        if kind and as_of:
            signals[ticker].append((_aware(as_of), kind))
    window = timedelta(days=lookback_days)
    buckets: dict[str, dict[str, Any]] = {}
    for lot in closed:
        entry_dt = lot.get("_entry_dt")
        kinds = {kind for as_of, kind in signals[lot["ticker"]]
                 if entry_dt is not None and entry_dt - window <= as_of <= entry_dt}
        for kind in kinds or {"unattributed"}:
            b = buckets.setdefault(kind, {"lots": 0, "wins": 0, "pnl": 0.0})
            b["lots"] += 1
            if lot["pnl"] > 0:
                b["wins"] += 1
            b["pnl"] += lot["pnl"]
    return {
        kind: {
            "lots": b["lots"],
            "wins": b["wins"],
            "pnl": round(b["pnl"], 2),
            "hit_rate_pct": round(100.0 * b["wins"] / b["lots"], 1) if b["lots"] else 0.0,
        }
        for kind, b in sorted(buckets.items(), key=lambda kv: -kv[1]["pnl"])
    }
