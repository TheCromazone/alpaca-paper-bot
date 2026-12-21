"""Intelligence layer — Portfolio Digest, PORT-lite attribution, the
strategy-drift audit, the events timeline and the ranked screener. Backs
``/intel/*`` (api/intel_api.py) and the Desk's intel tools
(bot/llm/chat_tools_intel.py).

Read-only over the local DB: no broker call, no network. Every function
degrades to empty lists / nulls on an empty DB. Units: every percent and
weight is percent points (−7.0 = −7%), same as ``bot.metrics``; datetimes
are ISO-8601 with offset. Guard, stop-protection, dial and name helpers come
from ``api.terminal`` so no panel disagrees with this one.
"""
from __future__ import annotations

import math
import operator
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import fmean, pstdev

from sqlalchemy import desc, or_, select

from api import terminal as term
from bot import core, events, metrics
from bot import performance as perf
from bot import schedule as schedule_mod
from bot.config import (
    FIXED_INCOME_UNIVERSE,
    FULL_UNIVERSE,
    LLM_MAX_POSITIONS,
    LLM_MAX_SECTOR_EXPOSURE_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
    LLM_MIN_THESIS_CHARS,
)
from bot.db import Decision, EarningsCalendar, PortfolioSnapshot, SessionLocal, Signal, Trade
from bot.risk import sector

NY = metrics.NY
_TOD = {"bmo": "before open", "amc": "after close"}


def _utc(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _r2(x: float | None) -> float | None:
    """Two-decimal round without a negative zero (JSON keeps the sign)."""
    r = term._r(x, 2)
    return None if r is None else r + 0.0


def _pp(points: float) -> str:
    # Round first so a flat −0.003 pt day reads "0.00%", not "−0.00%".
    return term._pct((round(points, 2) + 0.0) / 100)


def _earnings(s, tickers, start: date, end: date) -> list[tuple[str, date, str | None]]:
    """Next report per ticker with start ≤ date ≤ end. Rows are stamped 00:00
    UTC of the report day: compare and read them as dates, never via ET."""
    if not tickers:
        return []
    rows = s.execute(
        select(EarningsCalendar.ticker, EarningsCalendar.report_date, EarningsCalendar.time_of_day)
        .where(EarningsCalendar.ticker.in_(list(tickers)))
        .where(EarningsCalendar.report_date >= datetime.combine(start, time(), tzinfo=timezone.utc))
        .where(EarningsCalendar.report_date < datetime.combine(end + timedelta(days=1), time(), tzinfo=timezone.utc))
        .order_by(EarningsCalendar.report_date)
    ).all()
    seen: dict[str, tuple[str, date, str | None]] = {}
    for t, rd, tod in rows:
        seen.setdefault(t, (t, term._report_day(rd), tod))
    return list(seen.values())


def _close_before(series: list[tuple[date, float]], day: date) -> float | None:
    return next((c for d, c in reversed(series) if d < day), None)


def _since(series: list[tuple[date, float]], day: date) -> float | None:
    """Latest close vs the close on/before ``day``, in percent points."""
    base = next((c for d, c in reversed(series) if d <= day), None)
    return metrics._pct(series[-1][1], base) if series and base else None


# ---------------------------------------------------------------------------
# 1 · Portfolio Digest
# ---------------------------------------------------------------------------


def _session_days(s, now: datetime) -> list[tuple[date, float, float | None, float]]:
    """Last despiked snapshot per trading day (ET) over two weeks →
    [(day, equity, spy_close, cash)]."""
    rows = s.execute(
        select(PortfolioSnapshot.at, PortfolioSnapshot.equity, PortfolioSnapshot.spy_close, PortfolioSnapshot.cash)
        .where(PortfolioSnapshot.at >= now - timedelta(days=14))
        .order_by(PortfolioSnapshot.at)
    ).all()
    by_day: dict[date, tuple] = {}
    for r in perf.despike_equity(rows):
        by_day[term._aware(r.at).astimezone(NY).date()] = (r.equity, r.spy_close, r.cash)
    bars = perf.spy_bar_closes(s)
    return term._trading_days_only(s, [(d, e, bars.get(d, sp), c) for d, (e, sp, c) in sorted(by_day.items())])


def digest(now: datetime | None = None) -> dict:
    now = _utc(now)
    today = metrics.today_ny(now)
    with SessionLocal() as s:
        held = term._held_positions(s)
        days = _session_days(s, now)
        latest = s.scalars(select(PortfolioSnapshot).order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
        bench = perf.benchmark_since_inception(s)
        upcoming = _earnings(s, [p.ticker for p in held], today, today + timedelta(days=7))
        buys = perf.buys_by_day(s, now - timedelta(days=7))

    cur = days[-1] if days else None
    prev = days[-2] if len(days) >= 2 else None
    day = cur[0] if cur else today
    equity = cur[1] if cur else (latest.equity if latest else None)
    day_pnl = cur[1] - prev[1] if cur and prev else None
    day_pnl_pct = metrics._pct(cur[1], prev[1]) if cur and prev else None
    bars = metrics.closes([p.ticker for p in held] + ["SPY"], days=21)
    # The sync stamps a live SPY price on every snapshot; daily bars are the
    # fallback, and only when that day's bar is already in.
    spy_day = metrics._pct(cur[2], prev[2]) if cur and prev else None
    if spy_day is None:
        spy = bars.get("SPY", [])
        spy_day = next((metrics._pct(spy[i][1], spy[i - 1][1]) for i in range(len(spy) - 1, 0, -1)
                        if spy[i][0] == day), None)
    vs_spy = day_pnl_pct - spy_day if day_pnl_pct is not None and spy_day is not None else None

    moves = []  # (symbol, $ today, % today) vs the last close before the session
    for p in held:
        pc = _close_before(bars.get(p.ticker, []), day)
        if pc and p.market_price:
            moves.append((p.ticker, perf.day_pnl(p.qty, p.market_price, pc, buys.get((p.ticker, day))), (p.market_price / pc - 1) * 100))
    drv = max(moves, key=lambda m: abs(m[1]), default=None)
    mov = max(moves, key=lambda m: abs(m[2]), default=None)
    inception = ({"bot_pct": bench["bot_return_pct"], "spy_pct": bench["spy_return_pct"],
                  "alpha_pts": bench["alpha_pct"]} if bench.get("available") else None)

    when = "today" if day == today else f"on {day:%a %b} {day.day}"
    if day_pnl is None:
        headline = "No session-over-session equity yet; the digest fills in after two trading days of syncs."
    else:
        headline = f"Book {_pp(day_pnl_pct or 0)} ({term._usd(day_pnl)}) {when}"
        headline += (f" vs SPY {_pp(spy_day)}: {abs(vs_spy):.2f} pts {'ahead' if vs_spy >= 0 else 'behind'}."
                     if vs_spy is not None else ".")
    bullets = []
    if drv:
        bullets.append(f"{drv[0]} drove the day: {term._usd(drv[1])} ({_pp(drv[2])}).")
    if mov and (not drv or mov[0] != drv[0]):
        bullets.append(f"Biggest mover: {mov[0]} {_pp(mov[2])}.")
    bullets.append(
        "Reporting within 7 days: " + ", ".join(
            f"{t} {d:%a %b} {d.day}" + (f" ({_TOD[tod]})" if tod in _TOD else "") for t, d, tod in upcoming) + "."
        if upcoming else "No held names report in the next 7 days.")
    bullets.append(
        f"Since inception: bot {_pp(inception['bot_pct'])} vs SPY {_pp(inception['spy_pct'])} "
        f"({inception['alpha_pts']:+.2f} pts)." if inception and inception["spy_pct"] is not None
        else "Since-inception comparison needs two account snapshots with SPY prices.")
    if latest and latest.equity:
        bullets.append(f"Cash {latest.cash / latest.equity * 100:.1f}% of equity "
                       f"(floor {LLM_MIN_CASH_RESERVE_PCT:.0%}) across {len(held)} names.")
    else:
        bullets.append(f"{len(held)} names held; no account snapshot yet.")

    return {
        "as_of": term._iso(latest.at) if latest else None,
        "session": day.isoformat(),
        "equity": term._r(equity, 2),
        "day_pnl": term._r(day_pnl, 2),
        "day_pnl_pct": _r2(day_pnl_pct),
        "spy_day_pct": _r2(spy_day),
        "vs_spy_pts": _r2(vs_spy),
        "top_driver": {"symbol": drv[0], "pnl_usd": round(drv[1], 2), "pct": round(drv[2], 2)} if drv else None,
        "top_mover": {"symbol": mov[0], "day_pct": round(mov[2], 2)} if mov else None,
        "upcoming": [{"symbol": t, "date": d.isoformat(), "time_of_day": tod, "days": (d - today).days}
                     for t, d, tod in upcoming],
        "inception": inception,
        "headline": headline,
        "bullets": bullets[:5],
    }


# ---------------------------------------------------------------------------
# 2 · Attribution (Bloomberg PORT-lite)
# ---------------------------------------------------------------------------

# SECTOR_MAP label → benchmark ETF (MONITOR_EXTRA; AGG from the universe).
# SECTOR_MAP's "Tech" also holds GOOGL/META/NFLX (XLC in GICS) and "Consumer"
# mixes staples into discretionary: the ETF is the nearest match, not exact.
# BroadETF and unmapped "Other" names are measured against SPY itself.
_SECTOR_ETF = {"Tech": "XLK", "Consumer": "XLY", "Financials": "XLF", "Healthcare": "XLV",
               "Industrials": "XLI", "Energy": "XLE", "Materials": "XLB", "RealEstate": "XLRE",
               "Utilities": "XLU", "FixedIncome": "AGG"}


def _trade_rows(s):
    """Same trade filter as performance._fifo_closed_lots (real, not cancelled)."""
    return s.execute(
        select(Trade.ticker, Trade.side, Trade.qty, Trade.submitted_at, Trade.sleeve)
        .where(Trade.dry_run == False)  # noqa: E712 — SQLAlchemy comparison
        .where(or_(Trade.status.is_(None), Trade.status.notin_(("canceled", "rejected"))))
    ).all()


def attribution(days: int = 30, now: datetime | None = None) -> dict:
    now = _utc(now)
    days = max(1, min(int(days), 365))
    start = now - timedelta(days=days)
    start_day = start.astimezone(NY).date()
    with SessionLocal() as s:
        held = term._held_positions(s)
        equity, cash = term._equity_now(s, held)
        bench = perf.benchmark_since_inception(s, since=start)
        lots = perf._fifo_closed_lots(s)
        trades = _trade_rows(s)
        # ponytail: windowed on the lot's EXIT over the all-time FIFO pass, with
        # signal_attribution's rule (signal kinds on the ticker ≤14 d before
        # entry). signal_attribution(since=) filters trades *before* matching,
        # which drops pre-window buy lots and mis-pairs FIFO. Give it an
        # exit-window option and this block can call it instead.
        win = [l for l in lots if l["exit_at"] and datetime.fromisoformat(l["exit_at"]) >= start]
        entries = [l["_entry_dt"] for l in win if l["_entry_dt"]]
        sigs = s.execute(
            select(Signal.ticker, Signal.kind, Signal.as_of)
            .where(Signal.ticker.in_(sorted({l["ticker"] for l in win})))
            .where(Signal.as_of >= min(entries) - timedelta(days=14))
        ).all() if entries else []

    syms = {p.ticker for p in held} | {_SECTOR_ETF.get(sector(p.ticker), "SPY") for p in held} | {"SPY"}
    bars = metrics.closes(sorted(syms), days=days + 10)
    spy = bars.get("SPY", [])
    spy_win = _since(spy, start_day)

    # ponytail: Brinson-lite. The benchmark is SPY held as one asset (its
    # sector weights aren't in the DB), so for each held name with weight w:
    #   allocation = w·(R_etf − R_spy)   being in that sector instead of SPY
    #   selection  = w·(R_name − R_etf)  our name vs its sector ETF
    # plus cash: w_cash·(0 − R_spy). Rows sum to the current book's return over
    # SPY's on the same spans. A name is measured from max(window start, its
    # open date): the close at the window start, or avg cost if opened inside
    # it. Closed positions show in totals / by_sleeve only; benchmarks use
    # daily closes while names use the last sync price. Upgrade: true
    # Brinson-Fachler needs S&P sector weights and daily holdings.
    acc: dict[str, dict] = {}
    if equity:
        for p in held:
            w = (p.market_value or 0) / equity
            opened = term._aware(p.opened_at).astimezone(NY).date() if p.opened_at else start_day
            ref_day = max(start_day, opened)
            ref = (next((c for d, c in reversed(bars.get(p.ticker, [])) if d <= start_day), None)
                   if opened < start_day else None) or p.avg_cost
            r = metrics._pct(p.market_price, ref) or 0.0
            sec = sector(p.ticker)
            etf = _SECTOR_ETF.get(sec, "SPY")
            r_spy = _since(spy, ref_day)
            r_b = _since(bars.get(etf, []), ref_day)
            if r_b is None:
                etf, r_b = "SPY", r_spy
            # ponytail: no bars at all → flat benchmark; the name's return lands in selection.
            r_b = r_b or 0.0
            r_spy = r_b if r_spy is None else r_spy
            a = acc.setdefault(sec, {"w": 0.0, "r": 0.0, "rb": 0.0, "alloc": 0.0, "sel": 0.0, "etf": etf})
            a["w"] += w
            a["r"] += w * r
            a["rb"] += w * r_b
            a["alloc"] += w * (r_b - r_spy)
            a["sel"] += w * (r - r_b)
    by_sector = [
        {"sector": sec, "weight": round(a["w"] * 100, 2), "return_pct": term._r(a["r"] / a["w"] if a["w"] else None, 2),
         "bench_symbol": a["etf"], "bench_return_pct": term._r(a["rb"] / a["w"] if a["w"] else None, 2),
         "allocation": round(a["alloc"], 3), "selection": round(a["sel"], 3),
         "total": round(a["alloc"] + a["sel"], 3)}
        for sec, a in sorted(acc.items(), key=lambda kv: -kv[1]["w"])
    ]
    if equity and cash is not None:
        wc = cash / equity
        alloc = wc * (0.0 - (spy_win or 0.0))
        by_sector.append({"sector": "Cash", "weight": round(wc * 100, 2), "return_pct": 0.0, "bench_symbol": "SPY",
                          "bench_return_pct": term._r(spy_win, 2), "allocation": round(alloc, 3),
                          "selection": 0.0, "total": round(alloc, 3)})
    # The rows above only see today's holdings. Everything else the book did
    # in the window — names sold, trims, adds, timing — is the residual, shown
    # as its own row so the table always sums to the active return.
    book_ret = bench["bot_return_pct"] if bench.get("available") else None
    spy_ret = spy_win if spy_win is not None else bench.get("spy_return_pct")
    if by_sector and book_ret is not None and spy_ret is not None:
        resid = (book_ret - spy_ret) - sum(r["total"] for r in by_sector)
        by_sector.append({"sector": "Trading (closed / resized)", "weight": None, "return_pct": None,
                          "bench_symbol": None, "bench_return_pct": None, "allocation": 0.0,
                          "selection": 0.0, "total": round(resid, 3)})

    src: dict[str, list] = defaultdict(lambda: [0, 0, 0.0])  # lots, wins, pnl
    for l in win:
        e = l["_entry_dt"]
        kinds = {k for t, k, at in sigs
                 if k and t == l["ticker"] and e and e - timedelta(days=14) <= term._aware(at) <= e}
        for k in kinds or {"unattributed"}:
            b = src[k]
            b[0] += 1
            b[1] += l["pnl"] > 0
            b[2] += l["pnl"]
    by_source = [{"source": k, "trades": n, "realized_pnl": round(p, 2), "win_rate": round(100.0 * w / n, 1)}
                 for k, (n, w, p) in sorted(src.items(), key=lambda kv: -kv[1][2])]

    # A sell realizes P/L to the sleeve that BOUGHT the lot (NULL sleeve = llm).
    buy_sleeve = {(t, term._aware(at).isoformat()): sl or "llm" for t, side, _, at, sl in trades if side == "buy"}

    def lot_sleeve(l: dict) -> str:
        return buy_sleeve.get((l["ticker"], l["entry_at"]), "llm")

    open_qty: dict[tuple[str, str], float] = defaultdict(float)
    for t, side, q, _, sl in trades:
        if side == "buy":
            open_qty[(t, sl or "llm")] += q or 0
    for l in lots:
        open_qty[(l["ticker"], lot_sleeve(l))] -= l["qty"]
    sleeves: dict[str, dict] = defaultdict(lambda: {"trades": 0, "realized_pnl": 0.0, "unrealized_pnl": 0.0})
    for _, _, _, at, sl in trades:
        if term._aware(at) >= start:
            sleeves[sl or "llm"]["trades"] += 1
    for l in win:
        sleeves[lot_sleeve(l)]["realized_pnl"] += l["pnl"]
    for p in held:  # unrealized split by the sleeves still holding open lots
        parts = {k[1]: q for k, q in open_qty.items() if k[0] == p.ticker and q > 1e-6}
        tot = sum(parts.values())
        for name, q in (parts.items() if tot else [("untracked", 1.0)]):
            sleeves[name]["unrealized_pnl"] += (p.unrealized_pnl or 0) * q / (tot or 1.0)
    by_sleeve = [{"sleeve": k, "trades": v["trades"], "realized_pnl": round(v["realized_pnl"], 2),
                  "unrealized_pnl": round(v["unrealized_pnl"], 2)} for k, v in sorted(sleeves.items())]

    avail = bench.get("available")
    return {
        "window_days": days,
        "totals": {
            "pnl": round(bench["equity"] - bench["start_equity"], 2) if avail else None,
            "return_pct": bench["bot_return_pct"] if avail else None,
            "spy_return_pct": term._r(spy_win, 2) if spy_win is not None else bench.get("spy_return_pct"),
        },
        "by_sector": by_sector,
        "by_source": by_source,
        "by_sleeve": by_sleeve,
    }


# ---------------------------------------------------------------------------
# 3 · Strategy-drift audit (memory/strategy.md, the checkable parts)
# ---------------------------------------------------------------------------

_HORIZON_DAYS = 56   # strategy.md: "1–8 week horizons"
_MIN_NAMES = 8       # strategy.md: "aim for 8–25 names"


def _check(cid: str, title: str, status: str = "ok", severity: int = 0, detail: str = "",
           symbols=()) -> dict:
    return {"id": cid, "title": title, "status": status, "severity": severity, "detail": detail,
            "symbols": list(symbols)}


def drift(now: datetime | None = None) -> dict:
    now = _utc(now)
    with SessionLocal() as s:
        # Picks only: the core sleeve (bot/core.py) is cash-equivalent — no
        # thesis, no horizon, no sector — so auditing it would only cry wolf.
        held = sorted((p for p in term._held_positions(s) if not core.is_core(p.ticker)),
                      key=lambda p: -(p.market_value or 0))
        equity, cash = term._equity_now(s, held)
        prot = term._stop_protection(s, now)
        theses: dict[str, tuple[str, datetime]] = {}
        if held:
            for t, reason, at in s.execute(
                select(Decision.ticker, Decision.reason, Decision.at)
                .where(Decision.ticker.in_([p.ticker for p in held]))
                .where(Decision.action.in_(("buy", "manual_buy")))
                .order_by(desc(Decision.at))
            ).all():
                theses.setdefault(t, (reason or "", term._aware(at)))
    syms = [p.ticker for p in held]
    weight = {p.ticker: (p.market_value or 0) / equity * 100 for p in held} if equity else {}
    checks = []

    missing = [t for t in syms if t not in theses]
    short = [t for t in syms if t in theses and len(theses[t][0].strip()) < LLM_MIN_THESIS_CHARS]
    stale = [t for t in syms if t in theses and (now - theses[t][1]).days > _HORIZON_DAYS]
    notes = [f"no buy thesis on record: {', '.join(missing)}" if missing else "",
             f"under {LLM_MIN_THESIS_CHARS} chars: {', '.join(short)}" if short else "",
             f"older than {_HORIZON_DAYS // 7} weeks: {', '.join(stale)}" if stale else ""]
    detail = "; ".join(n for n in notes if n) or (f"All {len(syms)} names carry a thesis." if syms else "No positions.")
    checks.append(_check("thesis", "Thesis on record", *(("breach", 2) if missing else ("watch", 1) if short or stale
                                                         else ("ok", 0)), detail, dict.fromkeys(missing + short + stale)))

    age = {p.ticker: (now - term._aware(p.opened_at)).days for p in held if p.opened_at}
    over = [t for t in syms if age.get(t, 0) > _HORIZON_DAYS]
    way = [t for t in over if age[t] > _HORIZON_DAYS * 1.5]
    checks.append(_check(
        "holding_period", "Holding period vs the 1–8 week horizon",
        *(("breach", 2) if way else ("watch", 1) if over else ("ok", 0)),
        ", ".join(f"{t} {age[t]}d" for t in over) + " held" if over else "Every name inside the horizon.", over))

    cap = LLM_MAX_SECTOR_EXPOSURE_PCT * 100
    sec_w: dict[str, float] = defaultdict(float)
    for t in syms:
        if sector(t) != "Other":  # the tool layer exempts unmapped names too
            sec_w[sector(t)] += weight.get(t, 0.0)
    hot = {k: v for k, v in sec_w.items() if v >= cap - 5}
    checks.append(_check(
        "sector", f"Sector concentration (cap {cap:.0f}%)",
        *(("breach", 3) if any(v > cap for v in hot.values()) else ("watch", 1) if hot else ("ok", 0)),
        ", ".join(f"{k} {v:.1f}%" for k, v in sorted(hot.items(), key=lambda kv: -kv[1]))
        or (f"Largest: {max(sec_w, key=sec_w.get)} {max(sec_w.values()):.1f}%." if sec_w else "No sector exposure."),
        [t for t in syms if sector(t) in hot]))

    floor = LLM_MIN_CASH_RESERVE_PCT * 100
    cash_pct = cash / equity * 100 if equity and cash is not None else None
    checks.append(_check(
        "cash", f"Cash reserve (floor {floor:.0f}%)",
        *(("ok", 0) if cash_pct is None or cash_pct >= floor + 2 else ("watch", 1) if cash_pct >= floor
          else ("breach", 3)),
        f"Cash {cash_pct:.1f}% of equity." if cash_pct is not None else "No account snapshot yet."))

    bare = [p.ticker for p in held if not p.stop_order_id]
    if bare and not prot["synthetic_stops"]:
        why = "DRY_RUN is on" if prot["scheduler_alive"] else "the scheduler hasn't synced in 20 min"
        checks.append(_check("stops", "Stop protection", "breach", 3,
                             f"No broker stop and no synthetic stop ({why}): only a manual sell exits "
                             f"{', '.join(bare)}.", bare))
    else:
        checks.append(_check("stops", "Stop protection", detail=(
            f"{len(bare)} on the 5-min synthetic stop, {len(syms) - len(bare)} on broker stops."
            if syms else "No positions.")))

    pos_cap = term._dial()["pos"] * 100
    big = [t for t in syms if weight.get(t, 0) > pos_cap]
    checks.append(_check(
        "position_size", f"Single-name weight vs the dial cap ({pos_cap:.1f}%)",
        *(("breach", 2) if any(weight[t] > 2 * pos_cap for t in big) else ("watch", 1) if big else ("ok", 0)),
        ", ".join(f"{t} {weight[t]:.1f}%" for t in big) or "Every name within the entry cap.", big))

    n = len(syms)
    checks.append(_check(
        "name_count", f"Names vs the {_MIN_NAMES}–{LLM_MAX_POSITIONS} target",
        *(("breach", 3) if n > LLM_MAX_POSITIONS else ("watch", 1) if n < _MIN_NAMES else ("ok", 0)),
        f"{n} names held."))

    bonds = [t for t in syms if t in FIXED_INCOME_UNIVERSE]
    checks.append(_check(
        "bond_etf", "Bond ETFs are opt-in only", *(("watch", 1) if bonds else ("ok", 0)),
        f"Holding {', '.join(bonds)}: needs a specific rate/duration thesis." if bonds else "No bond ETFs held.",
        bonds))
    return {"as_of": now.isoformat(), "checks": checks}


def record_drift_events() -> int:
    """Daily 16:20 ET: write strategy-drift findings as agent events. A
    finding unchanged (same status, same symbols) from its last event is
    re-raised weekly, not daily: five standing findings were 50 identical
    toasts in two weeks. /intel/drift still shows the live audit."""
    from bot.db import AgentEvent
    last: dict[str, dict] = {}  # check id -> payload of its newest event this week
    with SessionLocal() as s:
        for p in s.scalars(
            select(AgentEvent.payload)
            .where(AgentEvent.kind == "drift", AgentEvent.at >= datetime.now(timezone.utc) - timedelta(days=6))
            .order_by(desc(AgentEvent.id))
        ):
            last.setdefault((p or {}).get("check"), p)
    n = 0
    for c in drift()["checks"]:
        prev = last.get(c["id"])
        if c["status"] == "ok" or (prev and prev.get("status") == c["status"]
                                   and sorted(prev.get("symbols") or []) == sorted(c["symbols"])):
            continue
        ev = events.record(
            "drift", "system", f"Strategy drift: {c['title']}", detail=c["detail"], severity=c["severity"],
            symbol=c["symbols"][0] if len(c["symbols"]) == 1 else None,
            payload={"check": c["id"], "status": c["status"], "symbols": c["symbols"]},
        )
        n += ev is not None
    return n


# ---------------------------------------------------------------------------
# 4 · Events timeline (Bloomberg EVTS / thinkorswim Calendar)
# ---------------------------------------------------------------------------

_LANES = [("earnings", "Earnings"), ("macro", "Macro"), ("routines", "Routines"),
          ("filings", "Filings"), ("rules", "Rule fires")]

# Hand-maintained: extend each year. Read 2026-10-14 from federalreserve.gov
# (FOMC calendar, updated 2026-10-07; 2027 dates tentative until confirmed;
# decision = 2nd meeting day, 14:00 ET) and bls.gov release schedules for CPI
# and the Employment Situation (08:30 ET). Dates already past are omitted.
_MACRO: dict[str, tuple[str, int, tuple[str, ...]]] = {
    "FOMC decision": ("14:00", 2, (
        "2026-10-28", "2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
        "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-08")),
    "CPI release": ("08:30", 2, (
        "2026-11-10", "2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13",
        "2027-05-12", "2027-06-10", "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14",
        "2027-11-10", "2027-12-10")),
    "Jobs report": ("08:30", 1, (
        "2026-11-06", "2026-12-04", "2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02",
        "2027-05-07", "2027-06-04", "2027-07-02", "2027-08-06", "2027-09-03", "2027-10-08",
        "2027-11-05", "2027-12-03")),
}


def _at_et(d: date, hhmm: str = "12:00") -> str:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(d, time(h, m), tzinfo=NY).isoformat()


def _nyse_days(start: date, end: date) -> set[date] | None:
    try:
        import pandas_market_calendars as mcal
        return {d.date() for d in mcal.get_calendar("NYSE").valid_days(start_date=start, end_date=end)}
    except Exception:  # ponytail: no calendar → weekends only (the cron already skips them)
        return None


def timeline(days: int = 21, now: datetime | None = None) -> dict:
    now = _utc(now)
    days = max(1, min(int(days), 120))
    today = metrics.today_ny(now)
    end_day, end, past = today + timedelta(days=days), now + timedelta(days=days), now - timedelta(days=14)
    items: list[dict] = []

    with SessionLocal() as s:
        held = {p.ticker for p in term._held_positions(s)}
        for t, d, tod in _earnings(s, sorted(set(FULL_UNIVERSE) | held), today, end_day):
            # Date-only: noon ET so any US-zone formatter lands on the right day.
            items.append({"lane": "earnings", "at": _at_et(d), "date": d.isoformat(), "all_day": True,
                          "title": f"{t} earnings", "symbol": t, "severity": 2 if t in held else 0,
                          "detail": ", ".join(x for x in (_TOD.get(tod), "held" if t in held else None) if x) or None})
        sigs = s.execute(
            select(Signal.ticker, Signal.kind, Signal.source, Signal.direction, Signal.amount, Signal.as_of)
            .where(Signal.kind.in_(("politician", "investor"))).where(Signal.as_of >= past)
            .order_by(desc(Signal.as_of)).limit(100)
        ).all()

    for title, (hhmm, sev, dates) in _MACRO.items():
        for ds in dates:
            d = date.fromisoformat(ds)
            if today <= d <= end_day:
                items.append({"lane": "macro", "at": _at_et(d, hhmm), "date": ds, "all_day": False,
                              "title": title, "symbol": None, "severity": sev, "detail": f"{hhmm} ET"})

    open_days = _nyse_days(today, end_day)
    dial = term._dial()
    what = {name: w.format(**dial) for name, *_, w in term._ROUTINES}
    for entry in schedule_mod.ROUTINE_SCHEDULE:
        fire = schedule_mod.next_firing_utc(entry, now)
        while fire <= end:
            # Daily routines skip NYSE holidays; the Friday review always runs.
            if entry["day_of_week"] != "mon-fri" or open_days is None or fire.astimezone(NY).date() in open_days:
                items.append({"lane": "routines", "at": fire.isoformat(), "title": entry["name"], "symbol": None,
                              "severity": 0, "detail": what.get(entry["name"])})
            fire = schedule_mod.next_firing_utc(entry, fire + timedelta(minutes=1))

    for t, kind, src, side, amount, at in sigs:
        verb = "bought" if side == "buy" else "sold"
        items.append({"lane": "filings", "at": term._iso(at), "symbol": t, "severity": 1 if t in held else 0,
                      "title": f"{src} {verb} {t}" if kind == "politician" else f"{src} 13F: {verb} {t}",
                      "detail": f"${amount:,.0f}" if amount else None})

    for e in events.recent(limit=200, kinds=["alert", "loop", "brief"]):
        if datetime.fromisoformat(e["at"]) >= past:
            items.append({"lane": "rules", "at": e["at"], "title": e["title"], "symbol": e["symbol"],
                          "severity": e["severity"], "detail": e["detail"]})

    items.sort(key=lambda i: datetime.fromisoformat(i["at"]))
    return {"from": past.isoformat(), "to": end.isoformat(),
            "lanes": [{"id": i, "label": label} for i, label in _LANES], "items": items}


# ---------------------------------------------------------------------------
# 5 · Ranked screener (IBKR / EQS-style)
# ---------------------------------------------------------------------------


class ScreenError(ValueError):
    """A bad screen request: the API answers 400, the Desk re-thinks."""


_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "==": operator.eq, "!=": operator.ne}
# The result rows' field names are the likeliest mix-up for a local model.
_ALIASES = {"ret_20d": "ret_20d_pct", "day_pct": "day_change_pct", "sentiment": "sentiment_24h",
            "politician_buys": "politician_buys_7d"}
DEFAULT_RANK = [{"metric": "ret_20d_pct", "weight": 1.0, "direction": "high"},
                {"metric": "sentiment_24h", "weight": 1.0, "direction": "high"},
                {"metric": "politician_buys_7d", "weight": 1.0, "direction": "high"}]


def _metric(raw) -> str:
    m = str(raw or "").strip()
    m = _ALIASES.get(m, m)
    if m not in metrics.SYMBOL_METRICS:
        raise ScreenError(f"unknown metric {raw!r}; use one of: {', '.join(metrics.SYMBOL_METRICS)}")
    return m


def _num(raw, what: str) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise ScreenError(f"{what} must be a number, got {raw!r}")
    if not math.isfinite(v):
        raise ScreenError(f"{what} must be finite")
    return v


def _fmt(metric: str, v: float) -> str:
    unit = metrics.SYMBOL_METRICS[metric][1]
    if unit == "%":
        return term._pct(v / 100, 1)
    if unit == "$":
        return f"${v:,.2f}"
    return f"{v:.0f}d" if unit == "d" else f"{round(v, 2):g}"


def screen(filters: list[dict] | None, rank_by: list[dict] | None = None, limit: int = 25,
           universe: str = "full") -> dict:
    if universe not in ("full", "held"):
        raise ScreenError("universe must be 'full' or 'held'")
    fs = []
    for f in filters or []:
        if not isinstance(f, dict):
            raise ScreenError("each filter is {metric, op, value}")
        op = str(f.get("op", "")).strip()
        if op not in _OPS:
            raise ScreenError(f"op {op!r} not supported; use one of: {' '.join(_OPS)}")
        m = _metric(f.get("metric"))
        fs.append({"metric": m, "op": op, "value": _num(f.get("value"), f"value for {m}")})
    rk = []
    for r in rank_by or DEFAULT_RANK:
        if not isinstance(r, dict):
            raise ScreenError("each rank_by entry is {metric, weight, direction}")
        direction = str(r.get("direction") or "high").lower()
        if direction not in ("high", "low"):
            raise ScreenError("direction must be 'high' or 'low'")
        m = _metric(r.get("metric"))
        w = _num(r.get("weight", 1.0), f"weight for {m}")
        if w <= 0:
            raise ScreenError(f"weight for {m} must be > 0")
        rk.append({"metric": m, "weight": w, "direction": direction})
    limit = max(1, min(int(limit or 25), 100))

    with SessionLocal() as s:
        held = term._held_positions(s)
        syms = ([p.ticker for p in held] if universe == "held"
                else sorted(set(FULL_UNIVERSE) | {p.ticker for p in held}))
        profiles = term._profiles(s, syms)
    # Held names get the last sync price as "live"; everything else is DB bars.
    m_all = metrics.symbol_metrics(syms, live_prices={p.ticker: p.market_price for p in held})

    stats = {}
    for r in rk:
        vals = sorted(v for x in m_all.values() if (v := x.get(r["metric"])) is not None)
        stats[r["metric"]] = (vals, fmean(vals) if vals else 0.0, pstdev(vals) if len(vals) > 1 else 0.0)

    def rank_term(metric: str, v: float | None, direction: str) -> tuple[float, float | None]:
        """Blend of percentile and normal-CDF z-score in 0…1, plus the raw
        percentile; a name missing the metric scores neutral 0.5."""
        vals, mu, sd = stats[metric]
        if v is None or not vals:
            return 0.5, None
        pct = (bisect_left(vals, v) + (bisect_right(vals, v) - bisect_left(vals, v)) / 2) / len(vals)
        zc = 0.5 * (1 + math.erf((v - mu) / sd / math.sqrt(2))) if sd else 0.5
        t = (pct + zc) / 2
        return (t, pct) if direction == "high" else (1 - t, pct)

    total_w = sum(r["weight"] for r in rk)
    rows = []
    for sym in syms:
        x = m_all.get(sym) or {}
        if not all(x.get(f["metric"]) is not None and _OPS[f["op"]](x[f["metric"]], f["value"]) for f in fs):
            continue
        parts = [(r, *rank_term(r["metric"], x.get(r["metric"]), r["direction"])) for r in rk]
        score = 100.0 * sum(r["weight"] * t for r, t, _ in parts) / total_w
        reasons = [f"{f['metric']} {_fmt(f['metric'], x[f['metric']])} {f['op']} {_fmt(f['metric'], f['value'])}"
                   for f in fs]
        for r, t, pct in parts:
            if pct is not None and t >= 0.75:
                k = max(1, round((1 - pct if r["direction"] == "high" else pct) * 100))
                reasons.append(f"{r['metric']} {_fmt(r['metric'], x[r['metric']])}, "
                               f"{'top' if r['direction'] == 'high' else 'lowest'} {k}%")
        pol = x.get("politician_buys_7d") or 0
        if pol and not any(rs.startswith("politician_buys_7d") for rs in reasons):
            reasons.append(f"{pol:.0f} politician buy{'s' if pol != 1 else ''} in 7d")
        ed = x.get("earnings_in_days")
        if ed is not None and ed <= 7 and not any(rs.startswith("earnings_in_days") for rs in reasons):
            reasons.append(f"earnings in {ed:.0f}d")
        ed_int = int(ed) if ed is not None else None
        rows.append({
            "symbol": sym, "name": term._name(sym, profiles), "sector": sector(sym), "score": round(score, 1),
            "price": term._r(x.get("price"), 2), "day_pct": term._r(x.get("day_change_pct"), 2),
            "ret_20d": term._r(x.get("ret_20d_pct"), 2), "rsi14": term._r(x.get("rsi14"), 1),
            "sentiment": term._r(x.get("sentiment_24h"), 3), "politician_buys": int(pol),
            "earnings_in_days": ed_int, "reasons": reasons[:4],
        })
    rows.sort(key=lambda r: (-r["score"], r["symbol"]))
    return {"universe": universe, "filters_used": fs, "rank_by": rk, "matched": len(rows), "results": rows[:limit]}
