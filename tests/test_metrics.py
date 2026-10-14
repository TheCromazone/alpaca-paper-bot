from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from bot import metrics
from bot.db import NewsItem, Position, PriceHistory, SessionLocal, Signal


def _bars(sym, closes, end):
    with SessionLocal.begin() as s:
        for i, c in enumerate(closes):
            d = end - timedelta(days=len(closes) - 1 - i)
            s.add(PriceHistory(ticker=sym, trade_date=datetime(d.year, d.month, d.day, tzinfo=timezone.utc), close=c))


def test_symbol_metrics_from_daily_bars_and_live_price():
    now = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)  # 11:00 ET
    yesterday = metrics.today_ny(now) - timedelta(days=1)
    _bars("NVDA", [100.0 + i for i in range(60)], yesterday)  # last close 159
    with SessionLocal.begin() as s:
        s.add(Position(ticker="NVDA", qty=10, avg_cost=170.0, market_price=150, market_value=1500,
                       unrealized_pnl=0, peak_price=180.0))
        s.add(NewsItem(url_hash="h1", url="u", title="t", source="x", published_at=now - timedelta(hours=2),
                       tickers=["NVDA"], vader_score=-0.5))
        s.add(Signal(ticker="NVDA", kind="politician", source="Pelosi", direction="buy",
                     as_of=now - timedelta(days=2)))
    m = metrics.symbol_metrics(["nvda"], live_prices={"NVDA": 150.0}, now=now)["NVDA"]
    assert m["price"] == 150.0
    assert m["day_change_pct"] == pytest.approx((150 / 159 - 1) * 100)
    assert m["pnl_pct"] == pytest.approx((150 / 170 - 1) * 100)
    assert m["from_peak_pct"] == pytest.approx((150 / 180 - 1) * 100)
    assert m["sma50_gap_pct"] is not None and m["sma200_gap_pct"] is None
    assert 0 <= m["rsi14"] <= 100
    assert m["sentiment_24h"] == -0.5 and m["news_count_24h"] == 1 and m["politician_buys_7d"] == 1


def test_day_change_without_live_price_is_last_session_not_zero():
    now = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)
    _bars("AMD", [100.0, 110.0], metrics.today_ny(now) - timedelta(days=1))
    m = metrics.symbol_metrics(["AMD"], now=now)["AMD"]
    assert m["price"] == 110.0 and m["day_change_pct"] == pytest.approx(10.0)


def test_rsi_extremes():
    assert metrics._rsi([float(i) for i in range(30)]) == 100.0
    assert metrics._rsi([float(30 - i) for i in range(30)]) == pytest.approx(0.0)
    assert metrics._rsi([1.0] * 5) is None
