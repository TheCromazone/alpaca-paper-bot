"""Per-symbol and portfolio metrics shared by alerts/Loops (``bot.rules``)
and the screener (``bot.intel``). One definition per metric, so a Loop and
a screen that say ``rsi14 < 30`` mean the same number.

Everything reads the local DB (daily bars, positions, news, signals,
earnings, regime, snapshots). Live prices are optional and passed in — the
caller decides whether a broker call is worth it — and override the last
close as ``price``. Percent metrics are in percent points (−7.0 = −7%).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import fmean
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select

from bot.db import (
    EarningsCalendar,
    MarketRegime,
    NewsItem,
    PortfolioSnapshot,
    Position,
    PriceHistory,
    SessionLocal,
    Signal,
)

NY = ZoneInfo("America/New_York")

# id: (label, unit, example clause value)
SYMBOL_METRICS: dict[str, tuple[str, str, float]] = {
    "price": ("Last price", "$", 120.0),
    "day_change_pct": ("Change today", "%", -3.0),
    "pnl_pct": ("P/L vs avg cost (held)", "%", -7.0),
    "from_peak_pct": ("Drawdown from peak (held)", "%", -10.0),
    "weight_pct": ("Weight in the book (held)", "%", 8.0),
    "rsi14": ("RSI(14), daily", "", 30.0),
    "sma50_gap_pct": ("Price vs 50-day average", "%", 0.0),
    "sma200_gap_pct": ("Price vs 200-day average", "%", 0.0),
    "ret_20d_pct": ("20-day return", "%", 10.0),
    "sentiment_24h": ("Mean news sentiment, 24h (−1…+1)", "", -0.3),
    "news_count_24h": ("Headlines, 24h", "", 5.0),
    "politician_buys_7d": ("Politician buys, 7d", "", 1.0),
    "earnings_in_days": ("Days to next earnings", "d", 3.0),
}
PORTFOLIO_METRICS: dict[str, tuple[str, str, float | str]] = {
    "vix": ("VIX", "", 25.0),
    "spy_day_change_pct": ("SPY change today", "%", -2.0),
    "regime": ("Market regime (risk_on|neutral|risk_off)", "", "risk_off"),
    "equity_day_change_pct": ("Account change today", "%", -2.0),
    "cash_pct": ("Cash share of equity", "%", 8.0),
}


def today_ny(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(NY).date()


def _d(dt: datetime) -> date:
    # Daily bars and earnings dates are stored as 00:00 UTC of the day: read
    # them as dates, never convert to ET (that shows the previous evening).
    return dt.date()


def _rsi(closes: list[float], n: int = 14) -> float | None:
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for a, b in zip(closes[:n], closes[1:n + 1]):
        ch = b - a
        gains += max(ch, 0.0)
        losses += max(-ch, 0.0)
    avg_g, avg_l = gains / n, losses / n
    for a, b in zip(closes[n:], closes[n + 1:]):
        ch = b - a
        avg_g = (avg_g * (n - 1) + max(ch, 0.0)) / n
        avg_l = (avg_l * (n - 1) + max(-ch, 0.0)) / n
    if avg_l == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_g / avg_l)


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or not b:
        return None
    return (a / b - 1.0) * 100.0


def closes(symbols: list[str], days: int = 400) -> dict[str, list[tuple[date, float]]]:
    """Daily closes, oldest first."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out: dict[str, list[tuple[date, float]]] = defaultdict(list)
    if not symbols:
        return out
    with SessionLocal() as s:
        rows = s.execute(
            select(PriceHistory.ticker, PriceHistory.trade_date, PriceHistory.close)
            .where(PriceHistory.ticker.in_(symbols))
            .where(PriceHistory.trade_date >= since)
            .order_by(PriceHistory.trade_date)
        ).all()
    for t, d, c in rows:
        if c is not None:
            out[t].append((_d(d), float(c)))
    return out


def symbol_metrics(symbols: list[str], *, live_prices: dict[str, float] | None = None,
                   now: datetime | None = None) -> dict[str, dict[str, float | None]]:
    now = now or datetime.now(timezone.utc)
    syms = sorted({s.upper() for s in symbols if s})
    live = {k.upper(): v for k, v in (live_prices or {}).items() if v}
    today = today_ny(now)
    bars = closes(syms)
    with SessionLocal() as s:
        pos = {p.ticker: p for p in s.scalars(select(Position).where(Position.ticker.in_(syms))).all()}
        snap = s.scalars(select(PortfolioSnapshot).order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
        news = s.execute(
            select(NewsItem.tickers, NewsItem.vader_score)
            .where(NewsItem.published_at >= now - timedelta(hours=24))
        ).all()
        pol = s.execute(
            select(Signal.ticker).where(Signal.ticker.in_(syms)).where(Signal.kind == "politician")
            .where(Signal.direction == "buy").where(Signal.as_of >= now - timedelta(days=7))
        ).all()
        earn = s.execute(
            select(EarningsCalendar.ticker, EarningsCalendar.report_date)
            .where(EarningsCalendar.ticker.in_(syms))
            .where(EarningsCalendar.report_date >= datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc))
            .order_by(EarningsCalendar.report_date)
        ).all()
    equity = snap.equity if snap else None
    sent: dict[str, list[float]] = defaultdict(list)
    count: dict[str, int] = defaultdict(int)
    for tickers, score in news:
        for t in tickers or []:
            t = str(t).upper()
            if t in syms:
                count[t] += 1
                if score is not None:
                    sent[t].append(float(score))
    pol_n: dict[str, int] = defaultdict(int)
    for (t,) in pol:
        pol_n[t] += 1
    next_earn: dict[str, int] = {}
    for t, d in earn:
        next_earn.setdefault(t, (_d(d) - today).days)

    out: dict[str, dict[str, float | None]] = {}
    for sym in syms:
        series = bars.get(sym, [])
        prior = [c for d, c in series if d < today]
        todays = [c for d, c in series if d >= today]
        p = pos.get(sym)
        # Price source, freshest first. "Day change" is always the price vs
        # the close before the bar it comes from: with no live quote and no
        # bar for today yet (intraday, before the 16:30 ET refresh) the
        # last session's move — never a fake 0% from comparing yesterday's
        # close with itself.
        if live.get(sym) or todays:
            price = live.get(sym) or todays[-1]
            prev_close = prior[-1] if prior else None
            path = prior + [price]
        elif p is not None and p.market_price:  # the 5-min sync's mark
            price = p.market_price
            prev_close = prior[-1] if prior else None
            path = prior + [price]
        elif prior:
            price = prior[-1]
            prev_close = prior[-2] if len(prior) >= 2 else None
            path = prior
        else:
            price, prev_close, path = None, None, []
        out[sym] = {
            "price": price,
            "day_change_pct": _pct(price, prev_close),
            "pnl_pct": _pct(price, p.avg_cost) if p else None,
            "from_peak_pct": min(0.0, _pct(price, p.peak_price) or 0.0) if p and p.peak_price else None,
            "weight_pct": (p.qty * price / equity * 100.0) if p and price and equity else None,
            "rsi14": _rsi(path[-120:]),
            "sma50_gap_pct": _pct(price, fmean(path[-50:])) if len(path) >= 50 else None,
            "sma200_gap_pct": _pct(price, fmean(path[-200:])) if len(path) >= 200 else None,
            "ret_20d_pct": _pct(price, path[-21]) if len(path) >= 21 else None,
            "sentiment_24h": fmean(sent[sym]) if sent[sym] else None,
            "news_count_24h": float(count[sym]),
            "politician_buys_7d": float(pol_n[sym]),
            "earnings_in_days": float(next_earn[sym]) if sym in next_earn else None,
        }
    return out


def portfolio_metrics(*, live_prices: dict[str, float] | None = None,
                      now: datetime | None = None) -> dict[str, float | str | None]:
    now = now or datetime.now(timezone.utc)
    today = today_ny(now)
    # "Today" starts at the prior weekday's last snapshot. Weekend rows carry
    # Sunday-night overnight marks: on Mon 2026-11-09 a midnight baseline read
    # +1.25% for a session that was +1.9% from Friday.
    last_weekday = today - timedelta(days=1)
    while last_weekday.weekday() >= 5:
        last_weekday -= timedelta(days=1)
    cutoff = datetime.combine(last_weekday + timedelta(days=1), datetime.min.time(), tzinfo=NY).astimezone(timezone.utc)
    with SessionLocal() as s:
        reg = s.scalars(select(MarketRegime).order_by(desc(MarketRegime.as_of)).limit(1)).first()
        latest = s.scalars(select(PortfolioSnapshot).order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
        prior = s.scalars(select(PortfolioSnapshot).where(PortfolioSnapshot.at < cutoff)
                          .order_by(desc(PortfolioSnapshot.at)).limit(1)).first()
    spy = symbol_metrics(["SPY"], live_prices=live_prices, now=now).get("SPY", {})
    return {
        "vix": reg.vix if reg else None,
        "regime": reg.regime_label if reg else None,
        "spy_day_change_pct": spy.get("day_change_pct"),
        "equity_day_change_pct": _pct(latest.equity, prior.equity) if latest and prior else None,
        "cash_pct": (latest.cash / latest.equity * 100.0) if latest and latest.equity else None,
    }


def catalog() -> list[dict]:
    out = [{"id": k, "label": v[0], "scope": "symbol", "unit": v[1], "example": v[2]}
           for k, v in SYMBOL_METRICS.items()]
    out += [{"id": k, "label": v[0], "scope": "portfolio", "unit": v[1], "example": v[2]}
            for k, v in PORTFOLIO_METRICS.items()]
    return out
