"""The regime label has to notice a selloff while the slow trend still looks fine."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from bot import main
from bot.db import MarketRegime, PriceHistory, SessionLocal
from bot.signals.regime import _hold, _label
from tests.conftest import utcnow


def test_selloff_under_the_200d_is_risk_off_despite_the_ma_uptrend():
    # 2026-11-20: SPY −11% from its high and 5.6% under its 200d MA, VIX 36,
    # breadth 30%, while the 50/200 MA ratio still read +4%.
    crash = dict(vix=35.89, spy_trend=0.04, t10y2y=0.29, breadth_pct=29.8)
    assert _label(**crash) == "neutral"  # the MA ratio alone: what the bot traded on
    assert _label(**crash, spy_vs_200d=-0.056) == "risk_off"
    # 2026-11-18, two sessions earlier: VIX 24.6, breadth 45%, first close under the line.
    assert _label(24.56, 0.041, 0.27, 44.7, spy_vs_200d=-0.003) == "risk_off"


def test_above_the_200d_nothing_changes():
    # 2026-11-05: a −4.3% day with VIX 28, SPY still over the line → neutral, as before.
    assert _label(28.18, 0.05, 0.38, 51.1, spy_vs_200d=0.04) == "neutral"
    assert _label(14.0, 0.05, 0.3, 70.0, spy_vs_200d=0.06) == "risk_on"
    # A calm dip under the line is not stress on its own.
    assert _label(16.0, 0.03, 0.3, 50.0, spy_vs_200d=-0.01) == "neutral"


def test_risk_off_needs_a_clear_cross_of_the_200d_both_ways():
    # (day, raw label, SPY's gap to its 200d MA) as stored: the raw label
    # flipped on 11-24, 12-01, 12-04 and 12-18 and the core traded each one.
    stored = [("11-24", "risk_off", -0.0192), ("11-25", "risk_off", -0.0224), ("11-30", "risk_off", -0.0020),
              ("12-01", "risk_on", 0.0072), ("12-04", "risk_off", -0.0088), ("12-10", "risk_off", -0.0432),
              ("12-18", "neutral", -0.0116)]
    label, held = "neutral", []
    for _, raw, gap in stored:
        label = _hold(raw, label, gap)
        held.append(label)
    assert held == ["neutral"] + ["risk_off"] * 6              # one flip, on the real break
    assert _hold("neutral", "risk_off", 0.031) == "neutral"    # a clear recovery ends it
    assert _hold("risk_on", "neutral", 0.004) == "risk_on"     # the other labels are untouched
    assert _hold("risk_off", None, None) == "risk_off"         # no price history: trust the raw label


def test_compute_today_holds_the_stored_label(monkeypatch):
    from bot.signals import regime
    monkeypatch.setattr(regime, "_fred_latest", lambda sid, **kw: [])
    monkeypatch.setattr(regime, "_yahoo_vix", lambda: [("2026-12-18", 16.0)])
    monkeypatch.setattr(regime, "_label", lambda *a, **k: "neutral")
    with SessionLocal.begin() as s:
        for i in range(260):  # flat at 100, last close +1%: inside the band
            s.add(PriceHistory(ticker="SPY", trade_date=utcnow() - timedelta(days=260 - i), close=101.0 if i == 259 else 100.0))
        s.add(MarketRegime(as_of=utcnow() - timedelta(days=1), regime_label="risk_off"))
    assert regime.compute_today()["regime_label"] == "risk_off"
    with SessionLocal() as s:
        row = s.scalars(select(MarketRegime).order_by(MarketRegime.id.desc())).first()
    assert (row.regime_label, row.meta["raw_label"]) == ("risk_off", "neutral")


def test_stale_regime_is_refreshed_before_a_routine(monkeypatch):
    ran: list[str] = []
    monkeypatch.setattr(main, "daily_price_refresh", lambda: ran.append("prices"))
    monkeypatch.setattr(main, "daily_regime_refresh", lambda: ran.append("regime"))
    main._catch_up_regime()  # fresh DB: nothing to be stale
    assert ran == []
    with SessionLocal.begin() as s:
        s.add(MarketRegime(as_of=utcnow() - timedelta(days=3), vix=18.7, regime_label="risk_on"))
    main._catch_up_regime()  # the PC slept through two evening snapshots
    assert ran == ["prices", "regime"]
    with SessionLocal.begin() as s:
        s.add(MarketRegime(as_of=utcnow() - timedelta(hours=14), vix=35.9, regime_label="risk_off"))
    main._catch_up_regime()  # last evening's row at 07:00 ET
    assert ran == ["prices", "regime"]
