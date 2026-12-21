"""Deterministic factor scorecard — the reproducible half of stock picking.

The LLM proposes, code scores. Every routine, the Desk and the post-mortems
read the same numbers off the same ``price_history`` / ``earnings_calendar``
rows, so a pick's "quant view" is auditable and its predictive power is
measurable instead of argued about.

Ported ideas:
- Vibe-Trading (``src/factors/zoo/academic``): cross-sectional academic price
  factors, z-scored per date — 12-1 momentum, 52-week-high proximity,
  1-month reversal, low volatility.
- ai-hedge-fund v2 (``portfolio/construction.py:blend_signals``): abstention
  is not neutral. A factor with no data for a name drops out of that name's
  weighted mean instead of dragging it toward zero.
- ai-hedge-fund v2 PEAD, rebuilt from prices: the abnormal earnings-day
  return (stock − SPY around the report, Brandt et al. 2008) drifts in its
  own direction for weeks; scored for 40 sessions after each report.
- Vibe-Trading's strict IC bench (``bench_runner_strict.py``): Spearman IC of
  each factor vs the forward return, non-overlapping horizons, one-bar lag
  (we act at the next open), a within-date shuffled control and a
  train/test split. A factor that comes back *reversed* on our own data gets
  zero weight in the composite — the only adaptive step, on purpose.
- ai-hedge-fund ``risk_manager.py``: 60-day volatility and the average
  correlation with the held book, used by ``place_buy`` to shrink (never
  grow) the dial's size cap.

No lookahead: every factor at date t uses closes up to t only
(``tests/test_quant.py`` corrupts the future and checks the past is
unchanged).
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
import pandas as pd
from sqlalchemy import func, select

from bot.config import CORE_SYMBOL, EQUITY_UNIVERSE, SECTOR_MAP
from bot.db import EarningsCalendar, PriceHistory, SessionLocal, Signal, Trade

# Single stocks only: broad ETFs in EQUITY_UNIVERSE (SPY, QQQ, …) aren't picks.
SCORED = [t for t in EQUITY_UNIVERSE if SECTOR_MAP.get(t) != "BroadETF"]
LLM_ERA_START = "2026-04-27"  # first LLM-routine trades; earlier rows are the retired quant

# Prior weights (literature, not fitted): momentum and 52w-high carry the
# trend premium, low-vol the quality/defensive one, EAR the earnings drift,
# reversal a small short-horizon tilt.
PRIOR_WEIGHTS = {"mom_12_1": 0.30, "high_52w": 0.20, "low_vol": 0.20,
                 "ear_drift": 0.20, "strev": 0.10, "pol_flow": 0.25}
EAR_WINDOW = 40          # sessions an earnings reaction keeps scoring
EAR_SCALE = 0.05         # a 5% abnormal reaction = one z unit
BENCH_HORIZON = 5        # forward-return horizon (sessions) for the IC bench
POL_WINDOW = 20         # sessions a politician disclosure keeps counting
POL_SCALE = 2.0         # net disclosures per z unit
MIN_NAMES = 5            # per-date cross-section needed for an IC
MIN_OBS = 30             # IC observations needed before a label means anything


def _zscore(df: pd.DataFrame) -> pd.DataFrame:
    """Cross-sectional z per date, winsorized at ±3."""
    mu = df.mean(axis=1)
    sd = df.std(axis=1).replace(0, np.nan)
    return df.sub(mu, axis=0).div(sd, axis=0).clip(-3, 3)


def price_factors(close: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Raw factor panels (dates × tickers) from closes. Uses only data at or
    before each row."""
    ret = close.pct_change(fill_method=None)
    return {
        "mom_12_1": close.shift(21) / close.shift(252) - 1,
        "high_52w": close / close.rolling(252, min_periods=200).max(),
        "strev": -(close / close.shift(21) - 1),
        "low_vol": -ret.rolling(60, min_periods=40).std(),
    }


def ear_panel(close: pd.DataFrame, reports: list[tuple[str, pd.Timestamp, str | None]],
              market: str = CORE_SYMBOL) -> pd.DataFrame:
    """Earnings-announcement abnormal return, live for EAR_WINDOW sessions
    from the reaction day. Reaction day = the report day for a pre-market
    report, else the next session (after close / unknown)."""
    out = pd.DataFrame(np.nan, index=close.index, columns=close.columns)
    if market not in close.columns:
        return out
    idx = close.index
    for ticker, day, tod in reports:
        if ticker not in close.columns:
            continue
        pos = idx.searchsorted(day)  # first session on/after the report day
        if pos < len(idx) and idx[pos] == day and (tod or "").lower() != "bmo":
            pos += 1
        if pos <= 0 or pos >= len(idx):
            continue
        p, m = close[ticker], close[market]
        ear = (p.iloc[pos] / p.iloc[pos - 1] - 1) - (m.iloc[pos] / m.iloc[pos - 1] - 1)
        if not math.isfinite(ear):
            continue
        out.iloc[pos:pos + EAR_WINDOW, out.columns.get_loc(ticker)] = ear
    return out


def flow_panel(close: pd.DataFrame, events: list[tuple[str, object, str]],
               window: int = POL_WINDOW) -> pd.DataFrame:
    """Net disclosed politician buys − sells per name over the last ``window``
    sessions, counted from the first session after each disclosure (filings
    land after hours). Zero flow = abstain (NaN), like ear_drift: only names
    with activity get pushed. On our data House buys led SPY by +1.2% over
    20 sessions (t≈4, ``signal_study``)."""
    counts = np.zeros(close.shape)
    idx, cols = close.index, {c: i for i, c in enumerate(close.columns)}
    for ticker, day, side in events:
        j = cols.get(ticker)
        if j is None:
            continue
        pos = idx.searchsorted(pd.Timestamp(day).tz_localize(None).normalize(), side="right")
        if pos < len(idx):
            counts[pos, j] += 1 if side == "buy" else -1
    net = pd.DataFrame(counts, index=idx, columns=close.columns).rolling(window, min_periods=1).sum()
    return (net / POL_SCALE).clip(-3, 3).where(net != 0)


def composite(z: dict[str, pd.DataFrame], weights: dict[str, float]) -> pd.DataFrame:
    """Abstention-aware weighted mean: a NaN factor drops out of the name's
    denominator instead of counting as neutral."""
    num = den = None
    for name, w in weights.items():
        if w <= 0 or name not in z:
            continue
        f = z[name]
        part, has = (f * w).fillna(0.0), f.notna() * w
        num = part if num is None else num + part
        den = has if den is None else den + has
    if num is None:
        return pd.DataFrame()
    return num / den.replace(0, np.nan)


def _ic_series(f: pd.DataFrame, fwd: pd.DataFrame, rows: list) -> pd.Series:
    """Spearman IC per sampled date (rank both, Pearson on ranks)."""
    vals = {}
    for d in rows:
        a, b = f.loc[d], fwd.loc[d]
        ok = a.notna() & b.notna()
        if ok.sum() < MIN_NAMES:
            continue
        ra, rb = a[ok].rank(), b[ok].rank()
        if ra.std() > 0 and rb.std() > 0:
            vals[d] = float(np.corrcoef(ra, rb)[0, 1])
    return pd.Series(vals, dtype=float)


def _shuffle_rows(f: pd.DataFrame, rows, rng) -> pd.DataFrame:
    """Control panel: each date's factor values permuted among the names
    that have one, so the control keeps the same cross-section."""
    arr = f.loc[rows].to_numpy(dtype=float, copy=True)
    for row in arr:
        m = ~np.isnan(row)
        row[m] = rng.permutation(row[m])
    return pd.DataFrame(arr, index=rows, columns=f.columns)


def _t(s: pd.Series) -> float | None:
    if len(s) < 3 or s.std() == 0:
        return None
    return float(s.mean() / (s.std() / math.sqrt(len(s))))


def bench(z: dict[str, pd.DataFrame], close: pd.DataFrame,
          horizon: int = BENCH_HORIZON, seeds: int = 5) -> dict[str, dict]:
    """Strict IC bench per factor. Forward return = close[t+1+h]/close[t+1]−1
    (one-bar lag: a score at t's close trades at t+1). Dates sampled every
    ``horizon`` rows, anchored at the end, so windows don't overlap."""
    fwd = close.shift(-1 - horizon) / close.shift(-1) - 1
    valid = [d for d in close.index if fwd.loc[d].notna().any()]
    rows = valid[::-1][::horizon][::-1]
    out: dict[str, dict] = {}
    for name, f in z.items():
        ic = _ic_series(f, fwd, rows)
        n = len(ic)
        rec: dict = {"n": n, "ic": round(float(ic.mean()), 4) if n else None,
                     "t": None, "pos_ratio": None, "alpha_t": None, "train_t": None,
                     "test_t": None, "label": "insufficient"}
        if n >= 3:
            rng = np.random.default_rng(42)
            ctrl = [_ic_series(_shuffle_rows(f, ic.index, rng), fwd, list(ic.index)).reindex(ic.index)
                    for _ in range(seeds)]
            alpha = ic - pd.concat(ctrl, axis=1).mean(axis=1)
            half = n // 2
            # Smallest mean IC this sample could call significant (t = 2):
            # ~0.03 on two years of our ~90 names, about where real large-cap
            # factors sit, so "dead" usually means unresolved, not refuted.
            rec["mde_ic"] = round(2 * float(ic.std()) / math.sqrt(n), 4)
            rec.update(t=_round(_t(ic)), pos_ratio=round(float((ic > 0).mean()), 3),
                       alpha_t=_round(_t(alpha)), train_t=_round(_t(ic.iloc[:half])),
                       test_t=_round(_t(ic.iloc[half:])))
        if n >= MIN_OBS:
            rec["label"] = _label(rec)
        out[name] = rec
    return out


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 2)


def _label(r: dict) -> str:
    """Vibe-Trading's strict labels: alive needs a positive IC, a t-stat
    and shuffled-control alpha ≥ 2, and the same sign in both halves;
    reversed is the mirror image. Anything else is dead (= keep the prior)."""
    ic, t, at = r["ic"] or 0.0, r["t"] or 0.0, r["alpha_t"] or 0.0
    tr, te = r["train_t"] or 0.0, r["test_t"] or 0.0
    if ic > 0.02 and t >= 2 and at >= 2 and tr > 0 and te > 0 and (r["pos_ratio"] or 0) >= 0.55:
        return "alive"
    if ic < -0.02 and t <= -2 and at <= -2 and tr < 0 and te < 0:
        return "reversed"
    return "dead"


def live_weights(status: dict[str, dict]) -> dict[str, float]:
    """Prior weights, with any factor our own data says is reversed zeroed."""
    return {k: (0.0 if status.get(k, {}).get("label") == "reversed" else w)
            for k, w in PRIOR_WEIGHTS.items()}


# ---- DB-backed model (cached per price-history state) ----------------------

def _fingerprint() -> tuple:
    with SessionLocal() as s:
        return tuple(s.execute(select(func.max(PriceHistory.trade_date),
                                      func.count(PriceHistory.id))).one())


def _load() -> tuple[pd.DataFrame, list, list]:
    with SessionLocal() as s:
        rows = s.execute(select(PriceHistory.ticker, PriceHistory.trade_date,
                                PriceHistory.close)).all()
        reps = s.execute(select(EarningsCalendar.ticker, EarningsCalendar.report_date,
                                EarningsCalendar.time_of_day)).all()
        pol = s.execute(select(Signal.ticker, Signal.as_of, Signal.direction)
                        .where(Signal.kind == "politician")).all()
    df = pd.DataFrame(rows, columns=["ticker", "date", "close"])
    if df.empty:
        return pd.DataFrame(), [], []
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
    close = df.pivot_table(index="date", columns="ticker", values="close", aggfunc="last").sort_index()
    # report_date is stored as 00:00 UTC of the report day: read it as a date.
    reports = [(t, pd.Timestamp(d).tz_localize(None).normalize(), tod) for t, d, tod in reps]
    return close, reports, [tuple(r) for r in pol]


@lru_cache(maxsize=2)
def _model(_fp: tuple) -> dict:
    close, reports, pol = _load()
    if close.empty:
        return {"close": close, "rets": close, "z": {}, "composite": pd.DataFrame(),
                "pct": pd.DataFrame(), "status": {}, "weights": dict(PRIOR_WEIGHTS), "as_of": None}
    names = [t for t in SCORED if t in close.columns]
    raw = price_factors(close[names])
    z = {k: _zscore(v) for k, v in raw.items()}
    z["ear_drift"] = (ear_panel(close, reports)[names] / EAR_SCALE).clip(-3, 3)
    z["pol_flow"] = flow_panel(close[names], pol)
    status = bench(z, close[names])
    weights = live_weights(status)
    comp = composite(z, weights)
    z["composite"] = comp
    status["composite"] = bench({"composite": comp}, close[names])["composite"]
    rets = close.pct_change(fill_method=None)
    return {"close": close, "rets": rets, "z": z, "composite": comp,
            "pct": comp.rank(axis=1, pct=True), "status": status, "weights": weights,
            "as_of": close.index[-1].date().isoformat() if len(close) else None}


def model() -> dict:
    return _model(_fingerprint())


def score_for(symbol: str) -> dict | None:
    """Latest scorecard for one name; None if it isn't in the scored universe
    (ETFs, the core) or has no composite yet."""
    m = model()
    sym = symbol.upper()
    comp = m["composite"]
    if comp.empty or sym not in comp.columns:
        return None
    last = comp.index[-1]
    c = comp.at[last, sym]
    if not math.isfinite(c):
        return None
    return {
        "as_of": m["as_of"], "composite_z": round(float(c), 3),
        "pct_rank": round(float(m["pct"].at[last, sym]), 3),
        "factors": {k: (None if not math.isfinite(v := float(m["z"][k].at[last, sym])) else round(v, 2))
                    for k in PRIOR_WEIGHTS},
    }


def ranking(n: int = 10) -> dict:
    m = model()
    comp = m["composite"]
    if comp.empty:
        return {"as_of": m["as_of"], "top": [], "bottom": []}
    last = comp.iloc[-1].dropna().sort_values(ascending=False)
    return {"as_of": m["as_of"], "top": [str(t) for t in last.index[:n]],
            "bottom": [str(t) for t in last.index[-n:][::-1]]}


def risk_stats(symbol: str, book: list[str]) -> dict:
    """60-day annualized vol of ``symbol`` and its average 60-day return
    correlation with the names in ``book``. None where data is missing."""
    rets = model()["rets"]
    sym = symbol.upper()
    if sym not in rets.columns:
        return {"vol60": None, "avg_corr": None}
    win = rets.iloc[-60:]
    r = win[sym]
    vol = float(r.std() * math.sqrt(252)) if r.notna().sum() >= 40 else None
    peers = [b for b in book if b in win.columns and b != sym]
    corrs = [c for b in peers if math.isfinite(c := float(r.corr(win[b])))]
    return {"vol60": None if vol is None else round(vol, 4),
            "avg_corr": round(sum(corrs) / len(corrs), 3) if corrs else None}


# ai-hedge-fund risk_manager bands, kept ≤1 so the dial stays the ceiling.
VOL_TARGET = 0.35  # annualized; names calmer than this keep the full cap


def size_multiplier(stats: dict) -> tuple[float, str]:
    """(multiplier, why) applied to the dial's per-buy cap."""
    mult, why = 1.0, []
    vol = stats.get("vol60")
    if vol and vol > VOL_TARGET:
        v = max(0.5, VOL_TARGET / vol)
        mult *= v
        why.append(f"60d vol {vol:.0%} > {VOL_TARGET:.0%} → ×{v:.2f}")
    corr = stats.get("avg_corr")
    if corr is not None and corr >= 0.6:
        c = 0.70 if corr >= 0.8 else 0.85
        mult *= c
        why.append(f"avg corr with book {corr:.2f} → ×{c:.2f}")
    return mult, "; ".join(why)


# ---- Event study: what our own signals did vs SPY afterwards ---------------

def _summary(xs: list[float]) -> dict:
    n = len(xs)
    if not n:
        return {"n": 0}
    s = pd.Series(xs)
    return {"n": n, "mean_excess": round(float(s.mean()), 4), "median": round(float(s.median()), 4),
            "hit_rate": round(float((s > 0).mean()), 3), "t": _round(_t(s))}


def event_study(events: list[tuple[str, object]], *, same_day: bool = False,
                horizons: tuple[int, ...] = (5, 20)) -> dict:
    """Excess return vs SPY ``h`` sessions after each (ticker, date) event.
    Entry is the close of the first session after the event date — a
    disclosure lands after hours — or the event day's own close when
    ``same_day`` (our own buys fill near that session's open). Simple excess,
    not a fitted market model: ponytail, upgrade to OLS α/β (ai-hedge-fund
    event_study) if beta differences start to matter."""
    close = model()["close"]
    if CORE_SYMBOL not in close.columns:
        return {}
    spy, idx = close[CORE_SYMBOL], close.index
    out: dict[int, list[float]] = {h: [] for h in horizons}
    for ticker, day in events:
        if ticker not in close.columns:
            continue
        ts = pd.Timestamp(day).tz_localize(None).normalize()
        pos = idx.searchsorted(ts, side="left" if same_day else "right")
        p = close[ticker]
        for h in horizons:
            if pos + h >= len(idx):
                continue
            ex = (p.iloc[pos + h] / p.iloc[pos] - 1) - (spy.iloc[pos + h] / spy.iloc[pos] - 1)
            if math.isfinite(ex):
                out[h].append(float(ex))
    return {f"{h}d": _summary(v) for h, v in out.items()}


def signal_study(top_sources: int = 8) -> dict:
    """Event study of every signal family the routines lean on: the LLM's own
    buys, politician disclosures (by chamber and by most active member), and
    13F increases. Use it to judge which sources deserve weight."""
    with SessionLocal() as s:
        buys = s.execute(
            select(Trade.ticker, Trade.submitted_at)
            .where(Trade.side == "buy").where(Trade.submitted_at >= LLM_ERA_START)
            .where(Trade.status.in_(("submitted", "filled")))
            .where((Trade.sleeve.is_(None)) | (Trade.sleeve == "llm"))
        ).all()
        sigs = s.execute(select(Signal.kind, Signal.source, Signal.direction, Signal.ticker,
                                Signal.as_of, Signal.meta)).all()
    out: dict = {"llm_buys": event_study([(t, d) for t, d in buys], same_day=True)}
    pol = [r for r in sigs if r.kind == "politician"]
    for chamber in ("house", "senate"):
        for side in ("buy", "sell"):
            ev = [(r.ticker, r.as_of) for r in pol
                  if r.direction == side and (r.meta or {}).get("chamber", "house") == chamber]
            out[f"politician_{chamber}_{side}"] = event_study(ev)
    counts = pd.Series([r.source for r in pol if r.direction == "buy"]).value_counts()
    out["politician_buy_by_member"] = {
        name: event_study([(r.ticker, r.as_of) for r in pol if r.source == name and r.direction == "buy"])
        for name in counts.index[:top_sources]
    }
    inv = [r for r in sigs if r.kind == "investor" and r.direction == "buy"]
    out["investor_13f_buy"] = event_study([(r.ticker, r.as_of) for r in inv])
    out["shadow_flow_basket"] = flow_basket_backtest()
    return out


def flow_basket_backtest(hold: int = 5, min_net: int = 1) -> dict:
    """Shadow strategy, no capital: every ``hold`` sessions buy, equal-weight,
    each single stock with ≥ ``min_net`` net House disclosure buys over the
    last POL_WINDOW sessions (the pol_flow panel); enter at the next session's close. Parameters
    are pre-registered (fixed 2026-10-19, before any out-of-sample data), so
    the result is evidence, not a fit. Compared with SPY and with the
    equal-weight universe — the basket must beat both to count as an edge.
    At 2026-10-19 (24 periods): basket +12.9% vs SPY +8.1% vs EW +9.7%,
    t 0.94 vs SPY, 0.52 vs EW — suggestive, not yet significant."""
    m = model()
    close = m["close"]
    if close.empty or CORE_SYMBOL not in close.columns:
        return {"periods": 0}
    names = [t for t in SCORED if t in close.columns]
    flow = m["z"].get("pol_flow")
    if flow is None:
        return {"periods": 0}
    net = flow * POL_SCALE  # back to raw net counts (NaN = no activity)
    idx = close.index
    first = net.notna().any(axis=1).values.argmax()
    rows = []
    for pos in range(first, len(idx) - hold - 1, hold):
        f = net.iloc[pos].dropna()
        picks = list(f[f >= min_net].index)
        if not picks:
            continue
        a, b = pos + 1, pos + 1 + hold
        gross = lambda cols: float((close[cols].iloc[b] / close[cols].iloc[a] - 1).mean())  # noqa: E731
        rows.append((gross(picks), gross([CORE_SYMBOL]), gross(names)))
    if not rows:
        return {"periods": 0}
    basket, spy, ew = (pd.Series(c) for c in zip(*rows))
    ex = basket - spy
    cum = lambda s: round(float((1 + s).prod() - 1), 4)  # noqa: E731
    return {"periods": len(rows), "params": {"window": POL_WINDOW, "hold": hold, "min_net": min_net},
            "basket_return": cum(basket), "spy_return": cum(spy), "equal_weight_universe_return": cum(ew),
            "mean_excess_vs_spy": round(float(ex.mean()), 4), "t_vs_spy": _round(_t(ex)),
            "t_vs_equal_weight": _round(_t(basket - ew)), "hit_rate": round(float((ex > 0).mean()), 3)}
