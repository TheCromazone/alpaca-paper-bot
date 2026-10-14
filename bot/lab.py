"""Research lab: routine replay (thinkorswim thinkBack), daily-bar backtests
(Composer / TrendSpider) and virtual sleeves (Robinhood / eToro sub-accounts).

Read-only over the local DB, no broker calls. Shared by ``/lab/*``
(``api/lab_api.py``), the Desk's lab tools and the MCP server. Everything
returns plain JSON-able dicts; bad requests raise ``LabError`` (HTTP 400).
"""
from __future__ import annotations

import bisect
import math
import operator
import re
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from statistics import fmean, stdev
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, or_, select

from bot.config import FULL_UNIVERSE
from bot.db import (
    LLMRun,
    PortfolioSnapshot,
    Position,
    PriceHistory,
    Proposal,
    SessionLocal,
    Signal,
    Trade,
)
from bot.metrics import _pct, _rsi

NY = ZoneInfo("America/New_York")


class LabError(ValueError):
    """A request the lab refuses (unknown strategy, bad DSL, too much work)."""


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return _aware(dt).isoformat(timespec="seconds") if dt else None


def _ny_day(dt: datetime) -> date:
    return _aware(dt).astimezone(NY).date()


def _r(v: float | None, n: int = 2) -> float | None:
    return round(v, n) if v is not None else None


def _ledger(s, *, until: datetime | None = None) -> list[Trade]:
    """Trades that moved real (paper) shares — same filter as
    ``performance._fifo_closed_lots``: no dry runs, no canceled/rejected."""
    q = (select(Trade).where(Trade.dry_run == False)  # noqa: E712
         .where(or_(Trade.status.is_(None), Trade.status.notin_(("canceled", "rejected"))))
         .order_by(Trade.submitted_at, Trade.id))
    if until is not None:
        q = q.where(Trade.submitted_at < until)
    return list(s.scalars(q).all())


class _Book:
    """FIFO lots per ticker across the whole account. A sell consumes the
    oldest lots first, whoever placed it, and the P/L lands on the sleeve
    that BOUGHT each lot (an llm buy closed by the synthetic stop is llm P/L)."""

    def __init__(self) -> None:
        self.lots: dict[str, deque] = defaultdict(deque)  # ticker -> [[qty, price, sleeve]]
        self.realized: dict[str, float] = defaultdict(float)

    def apply(self, t: Trade) -> None:
        if t.side == "buy":
            self.lots[t.ticker].append([float(t.qty), float(t.price), t.sleeve or "llm"])
            return
        left, q = float(t.qty), self.lots[t.ticker]
        while left > 1e-9 and q:
            lot = q[0]
            take = min(left, lot[0])
            self.realized[lot[2]] += (float(t.price) - lot[1]) * take
            lot[0] -= take
            left -= take
            if lot[0] <= 1e-9:
                q.popleft()
        # ponytail: shares sold beyond the ledger's lots (bought before the
        # ledger existed) have no cost basis and are ignored.


def _bars(symbols, *, since: date | None = None, until: date | None = None) -> dict[str, list[tuple]]:
    """Daily bars ``(date, open|None, close)`` per symbol, oldest first.
    Bars are stored at 00:00 UTC of the trading day: read as dates."""
    syms = sorted({s for s in symbols if s})
    out: dict[str, list[tuple]] = defaultdict(list)
    if not syms:
        return out
    q = (select(PriceHistory.ticker, PriceHistory.trade_date, PriceHistory.open, PriceHistory.close)
         .where(PriceHistory.ticker.in_(syms)).order_by(PriceHistory.trade_date))
    if since is not None:
        q = q.where(PriceHistory.trade_date >= datetime.combine(since, datetime.min.time(), tzinfo=timezone.utc))
    if until is not None:
        q = q.where(PriceHistory.trade_date < datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc))
    with SessionLocal() as s:
        for t, d, o, c in s.execute(q).all():
            if c is not None:
                out[t].append((d.date(), float(o) if o else None, float(c)))
    return out


def _close_on(series: list[tuple], d: date) -> float | None:
    """Last close on or before ``d``."""
    i = bisect.bisect_right(series, d, key=lambda b: b[0]) - 1
    return series[i][2] if i >= 0 else None


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def runs(limit: int = 30) -> list[dict]:
    limit = max(1, min(int(limit), 200))
    n_steps = func.coalesce(func.json_array_length(LLMRun.transcript), 0)
    with SessionLocal() as s:
        rows = s.execute(
            select(LLMRun.id, LLMRun.routine, LLMRun.started_at, LLMRun.finished_at,
                   LLMRun.status, LLMRun.tool_calls, n_steps)
            .order_by(desc(LLMRun.started_at), desc(LLMRun.id)).limit(limit)
        ).all()
    return [{"id": i, "routine": r, "started_at": _iso(a), "finished_at": _iso(b), "status": st,
             "tool_calls": n or 0, "has_transcript": bool(steps)}
            for i, r, a, b, st, n, steps in rows]


def latest_run_id(routine: str | None = None) -> int | None:
    q = select(LLMRun.id).order_by(desc(LLMRun.started_at), desc(LLMRun.id)).limit(1)
    if routine:
        q = q.where(LLMRun.routine == routine)
    with SessionLocal() as s:
        return s.scalar(q)


def _steps(r: LLMRun) -> tuple[list[dict], str]:
    if r.transcript:
        return list(r.transcript), "transcript"
    # Older runs (before LLMRun.transcript): rebuild what we can from the
    # compact tool_trace — names, args, ok, ms; no results, no reasoning.
    steps = [{"i": i, "turn": None, "kind": "tool", "at": None, "name": t.get("name"),
              "args": t.get("args", t.get("args_summary")), "ok": t.get("ok"), "ms": t.get("ms")}
             for i, t in enumerate(r.tool_trace or [])]
    if r.summary:
        steps.append({"i": len(steps), "turn": None, "kind": "text", "at": _iso(r.finished_at),
                      "text": r.summary})
    return steps, "tool_trace"


def replay(run_id: int) -> dict | None:
    """One routine run, step by step, with what it traded and how that
    turned out since. None when the run doesn't exist."""
    with SessionLocal() as s:
        r = s.get(LLMRun, run_id)
        if r is None:
            return None
        start = _aware(r.started_at)
        end = _aware(r.finished_at) or datetime.now(timezone.utc)
        # The routine's own orders: sleeve llm (NULL = pre-sleeve rows). A Desk
        # trade or synthetic stop that happened to land mid-run is not its.
        trades = s.scalars(
            select(Trade).where(Trade.submitted_at >= start, Trade.submitted_at <= end)
            .where(or_(Trade.sleeve.is_(None), Trade.sleeve == "llm"))
            .order_by(Trade.submitted_at, Trade.id)
        ).all()
        props = s.scalars(
            select(Proposal).where(Proposal.source == r.routine)
            .where(Proposal.created_at >= start, Proposal.created_at <= end).order_by(Proposal.id)
        ).all()
        snap = s.scalars(select(PortfolioSnapshot).where(PortfolioSnapshot.at <= start)
                         .order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
        book = _Book()
        for t in _ledger(s, until=start):
            book.apply(t)
        steps, steps_source = _steps(r)
        run = {
            "id": r.id, "routine": r.routine, "status": r.status, "model": r.model,
            "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
            "tool_calls": r.tool_calls or 0, "usd_cost": r.usd_cost,
            "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
            "summary": r.summary or "", "error": r.error,
            "has_transcript": steps_source == "transcript", "steps_source": steps_source,
        }
        trades_out = [{"id": t.id, "symbol": t.ticker, "side": t.side, "qty": t.qty, "price": t.price,
                       "notional": t.notional, "status": t.status, "dry_run": t.dry_run,
                       "sleeve": t.sleeve or "llm", "order_id": t.alpaca_order_id,
                       "submitted_at": _iso(t.submitted_at)} for t in trades]
        props_out = [{"id": p.id, "symbol": p.symbol, "side": p.side, "status": p.status,
                      "created_at": _iso(p.created_at),
                      "est_price": (p.review or {}).get("est_price")} for p in props]

    run_day = _ny_day(start)
    held = {tk: q for tk, q in book.lots.items() if q}
    picks: dict[tuple[str, str], tuple[float | None, str]] = {}
    for t in trades_out:
        picks.setdefault((t["symbol"], t["side"]), (t["price"], "trade"))
    for p in props_out:
        picks.setdefault((p["symbol"], p["side"]), (p["est_price"], "proposal"))
    bars = _bars(set(held) | {sym for sym, _ in picks})

    positions = []
    for tk, lots in sorted(held.items()):
        qty = sum(l[0] for l in lots)
        cost = sum(l[0] * l[1] for l in lots)
        px = _close_on(bars.get(tk, []), run_day - timedelta(days=1))
        positions.append({"symbol": tk, "qty": round(qty, 6), "avg_cost": _r(cost / qty if qty else None, 4),
                          "price": px, "value": _r(qty * px if px else None)})
    book_before = {
        "at": _iso(snap.at) if snap else None,
        "equity": snap.equity if snap else None,
        "cash": snap.cash if snap else None,
        # Rebuilt from the trade ledger (FIFO lots before the run), valued at
        # the prior close; misses anything bought before the ledger existed.
        "positions": positions, "positions_source": "ledger",
    }

    outcomes = []
    for (sym, side), (px, via) in picks.items():
        series = bars.get(sym, [])
        then = px or _close_on(series, run_day)
        last = series[-1] if series else None
        outcomes.append({
            "symbol": sym, "side": side, "via": via, "price_then": _r(then, 4),
            "price_now": last[2] if last else None, "as_of": last[0].isoformat() if last else None,
            "change_pct": _r(_pct(last[2], then)) if last else None,
            "days": (last[0] - run_day).days if last else None,
        })
    return {"run": run, "steps": steps, "trades": trades_out, "proposals": props_out,
            "book_before": book_before, "outcomes": outcomes}


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------

STRATEGY_TYPES = ("buy_hold", "sma_cross", "rsi_reversion", "politician_follow", "rule")
RULE_METRICS = ("price", "ret_20d_pct", "rsi14", "sma50_gap_pct", "sma200_gap_pct", "politician_buys_7d")
RULE_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
MAX_SLOTS = 10
SLIPPAGE = 0.0005          # 0.05% per side
MAX_SYMBOLS = 60
MAX_SPAN_DAYS = 3 * 366    # ≤ 3 years per run keeps the API responsive
WARMUP_DAYS = 300          # bars before `start` so SMA200 / RSI are live on day one
_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def _param(spec: dict, key: str, default: float, lo: float, hi: float, cast=float):
    try:
        v = cast(spec.get(key, default))
    except (TypeError, ValueError):
        raise LabError(f"{key} must be a number")
    if not math.isfinite(v) or not lo <= v <= hi:
        raise LabError(f"{key} must be between {lo} and {hi}")
    return v


def _symbol(v) -> str:
    sym = str(v or "").upper().strip()
    if not _SYMBOL_RE.match(sym):
        raise LabError(f"{v!r} is not a valid symbol")
    return sym


def _clause(c) -> dict:
    if not isinstance(c, dict):
        raise LabError("each clause must be an object {metric, op, value}")
    metric, op, value = c.get("metric"), c.get("op"), c.get("value")
    if metric not in RULE_METRICS:
        raise LabError(f"metric {metric!r} is not backtestable on daily bars; use one of {', '.join(RULE_METRICS)}")
    if op not in RULE_OPS:
        raise LabError(f"op {op!r} is not supported in backtests; use < <= > >=")
    try:
        if isinstance(value, bool):
            raise ValueError
        v = float(value)
    except (TypeError, ValueError):
        raise LabError(f"value for {metric} must be a number")
    if not math.isfinite(v):
        raise LabError(f"value for {metric} must be finite")
    out = {"metric": metric, "op": op, "value": v}
    if c.get("symbol"):
        out["symbol"] = _symbol(c["symbol"])
    return out


def _condition(cond) -> dict:
    if not isinstance(cond, dict) or not (cond.get("all") or cond.get("any")) or set(cond) - {"all", "any"}:
        raise LabError('condition must be {"all": [clauses]} and/or {"any": [clauses]}')
    out = {}
    for key in ("all", "any"):
        if key in cond:
            if not isinstance(cond[key], list) or not cond[key]:
                raise LabError(f"{key} must be a non-empty list of clauses")
            out[key] = [_clause(c) for c in cond[key]]
    return out


def parse_strategy(spec) -> dict:
    """Validate a strategy spec: ``{"type": ..., **params}`` (a nested
    ``params`` object or a bare type string also work)."""
    if isinstance(spec, str):
        spec = {"type": spec}
    if not isinstance(spec, dict):
        raise LabError('strategy must be an object like {"type": "sma_cross", "fast": 20, "slow": 50}')
    params = spec.get("params") if isinstance(spec.get("params"), dict) else {}
    spec = {**params, **{k: v for k, v in spec.items() if k != "params"}}
    kind = spec.get("type") or spec.get("kind")
    if kind == "buy_hold":
        return {"type": kind}
    if kind == "sma_cross":
        fast = _param(spec, "fast", 20, 2, 199, int)
        slow = _param(spec, "slow", 50, 3, 200, int)
        if fast >= slow:
            raise LabError("sma_cross needs fast < slow")
        return {"type": kind, "fast": fast, "slow": slow}
    if kind == "rsi_reversion":
        lo = _param(spec, "buy_below", 30, 1, 99)
        hi = _param(spec, "sell_above", 70, 1, 99)
        if lo >= hi:
            raise LabError("rsi_reversion needs buy_below < sell_above")
        return {"type": kind, "buy_below": lo, "sell_above": hi}
    if kind == "politician_follow":
        return {"type": kind, "hold_days": _param(spec, "hold_days", 30, 1, 365, int),
                "min_amount": _param(spec, "min_amount", 0, 0, 1e9)}
    if kind == "rule":
        return {"type": kind, "condition": _condition(spec.get("condition"))}
    raise LabError(f"unknown strategy type {kind!r}; use one of {', '.join(STRATEGY_TYPES)}")


def _day_arg(v, name: str) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise LabError(f"{name} must be a date YYYY-MM-DD")


class _Series:
    """One symbol's bars with O(1) SMAs and memoized metrics. Metric math
    mirrors ``bot.metrics.symbol_metrics`` so a backtested ``rsi14 < 30``
    means the number a live Loop would see at that close."""

    def __init__(self, bars: list[tuple], pol_days: list[date]) -> None:
        self.dates = [b[0] for b in bars]
        self.opens = [b[1] for b in bars]
        self.closes = [b[2] for b in bars]
        self.idx = {d: i for i, d in enumerate(self.dates)}
        self.cum = [0.0]
        for c in self.closes:
            self.cum.append(self.cum[-1] + c)
        self.pol = sorted(pol_days)
        self._memo: dict[tuple, float | None] = {}

    def at_or_before(self, d: date) -> int | None:
        i = bisect.bisect_right(self.dates, d) - 1
        return i if i >= 0 else None

    def sma(self, i: int, n: int) -> float | None:
        return (self.cum[i + 1] - self.cum[i + 1 - n]) / n if i + 1 >= n else None

    def metric(self, i: int, name: str) -> float | None:
        key = (i, name)
        if key not in self._memo:
            c = self.closes[i]
            if name == "price":
                v = c
            elif name == "ret_20d_pct":
                v = _pct(c, self.closes[i - 20]) if i >= 20 else None
            elif name == "rsi14":
                v = _rsi(self.closes[max(0, i - 119):i + 1])
            elif name in ("sma50_gap_pct", "sma200_gap_pct"):
                v = _pct(c, self.sma(i, 50 if name == "sma50_gap_pct" else 200))
            else:  # politician_buys_7d: disclosed within the 7 days ending on this bar
                d = self.dates[i]
                v = float(bisect.bisect_right(self.pol, d) - bisect.bisect_right(self.pol, d - timedelta(days=7)))
            self._memo[key] = v
        return self._memo[key]


def _politician_days(symbols, since: date, until: date, min_amount: float) -> tuple[dict[str, list[date]], int]:
    """Politician BUY signal dates per symbol. ``Signal.as_of`` is the
    filing (disclosure) date — the day the trade became public, typically
    up to 45 days after the trade itself — so acting the session after it
    has no lookahead. Rows without a filing date fall back to the trade
    date (see ``signals/politicians._signal_fields``): those ARE lookahead,
    so they're counted and reported in the notes."""
    out: dict[str, list[date]] = defaultdict(list)
    early = 0
    with SessionLocal() as s:
        rows = s.execute(
            select(Signal.ticker, Signal.as_of, Signal.amount, Signal.meta)
            .where(Signal.kind == "politician", Signal.direction == "buy")
            .where(Signal.ticker.in_(sorted(symbols)))
            .where(Signal.as_of >= datetime.combine(since - timedelta(days=8), datetime.min.time(), tzinfo=timezone.utc))
            .where(Signal.as_of < datetime.combine(until + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc))
        ).all()
    for t, as_of, amount, meta in rows:
        if (amount or 0.0) < min_amount:
            continue
        out[t].append(as_of.date())
        if not (meta or {}).get("disclosed_on"):
            early += 1
    return out, early


def _universe(start: date, end: date) -> list[str]:
    with SessionLocal() as s:
        have = set(s.scalars(
            select(PriceHistory.ticker).distinct()
            .where(PriceHistory.trade_date >= datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc))
            .where(PriceHistory.trade_date < datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc))
        ).all())
    return [t for t in FULL_UNIVERSE if t in have]


def _empty(strat: dict, start: date, end: date, syms: list[str], capital: float, notes: list[str]) -> dict:
    return {"strategy": strat, "start": start.isoformat(), "end": end.isoformat(), "symbols": syms,
            "capital": capital, "equity_curve": [], "trades": [], "notes": notes,
            "stats": {"total_return_pct": None, "cagr_pct": None, "max_drawdown_pct": None, "sharpe": None,
                      "win_rate": None, "trades": 0, "expectancy_pct": None, "spy_return_pct": None}}


def backtest(strategy, start=None, end=None, symbols=None, capital: float = 100_000.0) -> dict:
    """Daily-bar simulation, no lookahead: every decision uses data up to
    day t's close and fills at day t+1's open (close when the bar has no
    open), 0.05% slippage per side, equal-weight slots (≤10 concurrent,
    each sized equity/slots at the prior close). Positions still open at
    the end are marked at the last close. SPY is the benchmark."""
    strat = parse_strategy(strategy)
    try:
        capital = float(capital)
    except (TypeError, ValueError):
        raise LabError("capital must be a number")
    if not math.isfinite(capital) or not 1_000 <= capital <= 1e9:
        raise LabError("capital must be between 1,000 and 1,000,000,000")

    end_d = _day_arg(end, "end")
    if end_d is None:
        with SessionLocal() as s:
            last = s.scalar(select(func.max(PriceHistory.trade_date)))
        end_d = last.date() if last else datetime.now(timezone.utc).date()
    start_d = _day_arg(start, "start") or end_d - timedelta(days=365)
    if start_d >= end_d:
        raise LabError("start must be before end")
    if (end_d - start_d).days > MAX_SPAN_DAYS:
        raise LabError("a backtest covers at most 3 years")

    notes: list[str] = []
    if symbols:
        if isinstance(symbols, str):
            symbols = [x for x in re.split(r"[,\s]+", symbols) if x]
        syms = list(dict.fromkeys(_symbol(x) for x in symbols))
        if len(syms) > MAX_SYMBOLS:
            raise LabError(f"at most {MAX_SYMBOLS} symbols per backtest")
    else:
        syms = _universe(start_d, end_d)
        if strat["type"] == "politician_follow":
            pol_any, _ = _politician_days(syms, start_d, end_d, strat["min_amount"])
            syms = [t for t in syms if pol_any.get(t)]
        if len(syms) > MAX_SYMBOLS:
            notes.append(f"default universe capped to the first {MAX_SYMBOLS} of {len(syms)} symbols")
            syms = syms[:MAX_SYMBOLS]

    ctx_syms = {c["symbol"] for k in ("all", "any") for c in strat.get("condition", {}).get(k, []) if c.get("symbol")}
    needs_pol = strat["type"] == "politician_follow" or any(
        c["metric"] == "politician_buys_7d" for k in ("all", "any") for c in strat.get("condition", {}).get(k, []))
    pol: dict[str, list[date]] = {}
    if needs_pol:
        pol, early = _politician_days(set(syms) | ctx_syms, start_d - timedelta(days=WARMUP_DAYS), end_d,
                                      strat.get("min_amount", 0.0))
        notes.append("politician signals count from their filing date (as_of); entries fill the next session")
        if early:
            notes.append(f"{early} signal(s) lack a filing date and use the trade date — optimistic (lookahead) entries")
    raw = _bars(set(syms) | ctx_syms | {"SPY"}, since=start_d - timedelta(days=WARMUP_DAYS), until=end_d)
    series = {t: _Series(b, pol.get(t, [])) for t, b in raw.items()}
    tradeable = [t for t in syms if t in series and any(start_d <= d <= end_d for d in series[t].dates)]
    missing = [t for t in syms if t not in tradeable]
    if missing:
        notes.append(f"no bars in range for: {', '.join(missing[:20])}")
    cal = sorted({d for t in tradeable for d in series[t].dates if start_d <= d <= end_d})
    if len(cal) < 2:
        return _empty(strat, start_d, end_d, tradeable, capital, notes + ["not enough price history in range"])

    kind = strat["type"]
    cond = strat.get("condition", {})

    def holds(c: dict, sym: str, i: int, d: date) -> bool:
        if c.get("symbol"):
            ser = series.get(c["symbol"])
            j = ser.at_or_before(d) if ser else None
            if j is None:
                return False
        else:
            ser, j = series[sym], i
        v = ser.metric(j, c["metric"])
        return v is not None and RULE_OPS[c["op"]](v, c["value"])

    def signal(sym: str, i: int, d: date, nxt: date, held: dict | None) -> str | None:
        ser = series[sym]
        if kind == "buy_hold":
            return None if held else "buy"
        if kind == "sma_cross":  # long while fast SMA > slow SMA
            f, s_ = ser.sma(i, strat["fast"]), ser.sma(i, strat["slow"])
            if f is None or s_ is None:
                return None
            return "buy" if f > s_ and not held else "sell" if f < s_ and held else None
        if kind == "rsi_reversion":
            r = ser.metric(i, "rsi14")
            if r is None:
                return None
            return ("buy" if r < strat["buy_below"] and not held
                    else "sell" if r > strat["sell_above"] and held else None)
        if kind == "politician_follow":
            if held:
                return "sell" if (d - held["entry_date"]).days >= strat["hold_days"] else None
            # Filed on this bar's day or before the next session opens.
            k = bisect.bisect_left(ser.pol, d)
            return "buy" if k < len(ser.pol) and ser.pol[k] < nxt else None
        ok = all(holds(c, sym, i, d) for c in cond.get("all", [])) and (
            not cond.get("any") or any(holds(c, sym, i, d) for c in cond["any"]))
        return "buy" if ok and not held else "sell" if not ok and held else None

    spy = series.get("SPY")
    spy0 = _close_on(raw.get("SPY", []), cal[0]) if spy else None
    slots = min(MAX_SLOTS, len(tradeable))
    cash = capital
    pos: dict[str, dict] = {}
    pending: dict[str, str] = {}
    last_close: dict[str, float] = {}
    trades: list[dict] = []
    curve: list[dict] = []

    for k, d in enumerate(cal):
        # 1) Fill yesterday's decisions at today's open (sells first: they
        #    free cash and slots). A symbol without a bar today waits.
        for sym, side in sorted(pending.items(), key=lambda kv: (kv[1] != "sell", kv[0])):
            ser = series[sym]
            i = ser.idx.get(d)
            if i is None:
                continue
            del pending[sym]
            px = ser.opens[i] or ser.closes[i]
            if side == "sell":
                p = pos.pop(sym)
                fill = px * (1 - SLIPPAGE)
                cash += p["qty"] * fill
                trades.append({"symbol": sym, "entry_date": p["entry_date"].isoformat(), "exit_date": d.isoformat(),
                               "entry_price": round(p["entry_price"], 4), "exit_price": round(fill, 4),
                               "return_pct": round((fill / p["entry_price"] - 1) * 100, 2), "open": False})
                continue
            if len(pos) >= slots:
                continue  # no free slot: the signal is dropped, not queued
            equity = cash + sum(p["qty"] * last_close.get(t, p["entry_price"]) for t, p in pos.items())
            budget = min(cash, equity / slots)
            fill = px * (1 + SLIPPAGE)
            if budget < 1.0:
                continue
            cash -= budget
            pos[sym] = {"qty": budget / fill, "entry_price": fill, "entry_date": d}

        # 2) Mark at the close, record the curve.
        for sym in tradeable:
            i = series[sym].idx.get(d)
            if i is not None:
                last_close[sym] = series[sym].closes[i]
        equity = cash + sum(p["qty"] * last_close.get(t, p["entry_price"]) for t, p in pos.items())
        spy_px = _close_on(raw["SPY"], d) if spy0 else None
        curve.append({"date": d.isoformat(), "equity": round(equity, 2),
                      "benchmark": round(capital * spy_px / spy0, 2) if spy_px else None})

        # 3) Decide on today's close for tomorrow's open. The last bar has no
        #    tomorrow, so nothing decided on it can ever fill.
        if k + 1 == len(cal):
            break
        for sym in tradeable:
            i = series[sym].idx.get(d)
            if i is None or sym in pending:
                continue
            want = signal(sym, i, d, cal[k + 1], pos.get(sym))
            if want:
                pending[sym] = want

    for sym, p in pos.items():  # mark-to-market, no exit slippage (not a fill)
        px = last_close.get(sym, p["entry_price"])
        trades.append({"symbol": sym, "entry_date": p["entry_date"].isoformat(), "exit_date": None,
                       "entry_price": round(p["entry_price"], 4), "exit_price": round(px, 4),
                       "return_pct": round((px / p["entry_price"] - 1) * 100, 2), "open": True})

    return {"strategy": strat, "start": cal[0].isoformat(), "end": cal[-1].isoformat(),
            "symbols": tradeable, "capital": capital, "equity_curve": curve,
            "stats": _stats(curve, trades, capital), "trades": trades, "notes": notes}


def _stats(curve: list[dict], trades: list[dict], capital: float) -> dict:
    eq = [p["equity"] for p in curve]
    rets = [b / a - 1 for a, b in zip(eq, eq[1:]) if a]
    span = (date.fromisoformat(curve[-1]["date"]) - date.fromisoformat(curve[0]["date"])).days
    peak, mdd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        mdd = min(mdd, (v / peak - 1) * 100 if peak else 0.0)
    sd = stdev(rets) if len(rets) > 1 else 0.0
    r = [t["return_pct"] for t in trades]
    b0, b1 = curve[0]["benchmark"], curve[-1]["benchmark"]
    return {
        "total_return_pct": round((eq[-1] / capital - 1) * 100, 2),
        "cagr_pct": round(((eq[-1] / capital) ** (365.25 / span) - 1) * 100, 2) if span > 0 and eq[-1] > 0 else None,
        "max_drawdown_pct": round(mdd, 2),  # ≤ 0, percent points
        "sharpe": round(fmean(rets) / sd * math.sqrt(252), 2) if sd > 0 else None,  # daily, rf = 0
        "win_rate": round(sum(x > 0 for x in r) / len(r), 3) if r else None,  # fraction 0..1
        "trades": len(r),
        "expectancy_pct": round(fmean(r), 2) if r else None,  # mean return per trade
        "spy_return_pct": round((b1 / b0 - 1) * 100, 2) if b0 and b1 else None,
    }


# ---------------------------------------------------------------------------
# Sleeves
# ---------------------------------------------------------------------------


def sleeves() -> list[dict]:
    """Per virtual sub-account (``Trade.sleeve``, NULL = llm): activity,
    realized P/L (FIFO across the whole account, credited to the sleeve that
    bought each lot), unrealized P/L of its open lots, and a daily value
    curve = cumulative realized + mark-to-market of open lots at that close."""
    with SessionLocal() as s:
        ledger = _ledger(s)
        marks = {p.ticker: p.market_price for p in s.scalars(select(Position)).all()}
    if not ledger:
        return []
    bars = _bars({t.ticker for t in ledger}, since=_ny_day(ledger[0].submitted_at))
    days = sorted({b[0] for ser in bars.values() for b in ser} | {_ny_day(t.submitted_at) for t in ledger})
    book = _Book()
    counts: dict[str, dict] = {}
    curves: dict[str, list] = defaultdict(list)

    def unrealized(price_of) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for tk, lots in book.lots.items():
            for qty, cost, sl in lots:
                px = price_of(tk)
                out[sl] += qty * ((px if px else cost) - cost)
        return out

    ti = 0
    for d in days:
        while ti < len(ledger) and _ny_day(ledger[ti].submitted_at) <= d:
            t = ledger[ti]
            book.apply(t)
            c = counts.setdefault(t.sleeve or "llm", {"trades": 0, "buys": 0, "sells": 0})
            c["trades"] += 1
            c["buys" if t.side == "buy" else "sells"] += 1
            ti += 1
        u = unrealized(lambda tk: _close_on(bars.get(tk, []), d))
        for sl in counts:
            curves[sl].append({"date": d.isoformat(), "value": round(book.realized[sl] + u[sl], 2)})

    final = unrealized(lambda tk: marks.get(tk) or (bars[tk][-1][2] if bars.get(tk) else None))
    open_lots: dict[str, int] = defaultdict(int)
    for lots in book.lots.values():
        for lot in lots:
            open_lots[lot[2]] += 1
    return [{"sleeve": sl, **c, "realized_pnl": round(book.realized[sl], 2),
             "unrealized_pnl": round(final[sl], 2), "open_lots": open_lots[sl], "curve": curves[sl]}
            for sl, c in sorted(counts.items())]
