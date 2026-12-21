"""bot.intel: digest, attribution, drift audit, timeline, screener — seeded
temp DB, no network."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bot import events, intel, metrics
from bot.db import (
    AgentEvent,
    Decision,
    EarningsCalendar,
    JobRun,
    PortfolioSnapshot,
    Position,
    PriceHistory,
    SessionLocal,
    Signal,
    Trade,
)

NY = metrics.NY


def _midnight_utc(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def _series(s, sym: str, closes: list[float], end: date) -> None:
    for i, c in enumerate(closes):
        s.add(PriceHistory(ticker=sym, trade_date=_midnight_utc(end - timedelta(days=len(closes) - 1 - i)), close=c))


def _pos(t: str, qty: float, avg: float, price: float, *, opened: datetime | None = None) -> Position:
    return Position(ticker=t, qty=qty, avg_cost=avg, market_price=price, market_value=qty * price,
                    unrealized_pnl=qty * (price - avg), peak_price=max(avg, price),
                    opened_at=opened or datetime.now(timezone.utc))


def _trade(t: str, side: str, qty: float, price: float, at: datetime, sleeve: str | None = None) -> Trade:
    return Trade(ticker=t, side=side, qty=qty, price=price, notional=qty * price, submitted_at=at,
                 status="filled", dry_run=False, sleeve=sleeve)


@pytest.fixture
def client():
    from api.main import app
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_everything_degrades_on_an_empty_db(client):
    d = intel.digest()
    assert d["day_pnl"] is None and d["top_driver"] is None and d["upcoming"] == [] and d["inception"] is None
    assert d["headline"] and 3 <= len(d["bullets"]) <= 5
    a = intel.attribution()
    assert a["by_sector"] == a["by_source"] == a["by_sleeve"] == [] and a["totals"]["pnl"] is None
    checks = intel.drift()["checks"]
    assert {c["id"] for c in checks} >= {"thesis", "holding_period", "sector", "cash", "stops",
                                         "position_size", "name_count"}
    assert all(c["status"] in ("ok", "watch") for c in checks)
    assert [lane["id"] for lane in intel.timeline()["lanes"]] == ["earnings", "macro", "routines", "filings", "rules"]
    full = intel.screen([])
    assert full["results"] and all(r["score"] == 50.0 for r in full["results"])  # no data → neutral
    assert intel.screen([], universe="held")["results"] == []
    assert isinstance(intel.record_drift_events(), int)
    for path in ("/intel/digest", "/intel/attribution?days=7", "/intel/drift", "/intel/timeline?days=5"):
        assert client.get(path).status_code == 200, path
    assert client.post("/intel/screen", json={}).status_code == 200


def test_digest_day_pnl_driver_mover_and_earnings_dates():
    now = datetime.now(timezone.utc)
    today = metrics.today_ny(now)
    yday = today - timedelta(days=1)
    with SessionLocal.begin() as s:
        s.add(PortfolioSnapshot(at=datetime.combine(yday, time(12), tzinfo=NY), equity=100_000, cash=20_000,
                                buying_power=20_000, spy_close=500.0))
        s.add(PortfolioSnapshot(at=now, equity=101_000, cash=20_000, buying_power=20_000, spy_close=502.5))
        _series(s, "SPY", [498.0, 500.0], today)  # SPY bars mark yday + today as sessions
        _series(s, "NVDA", [100.0], yday)
        _series(s, "AAPL", [200.0], yday)
        s.add(_pos("NVDA", 10, 90, 110))     # +$100, +10%  → top mover
        s.add(_pos("AAPL", 100, 210, 196))   # −$400, −2%   → top $ driver
        s.add(_pos("XOM", 1, 100, 100))
        # Stored at 00:00 UTC of the report day — read as that date, never ET.
        s.add(EarningsCalendar(ticker="NVDA", report_date=_midnight_utc(today), time_of_day="amc"))
        s.add(EarningsCalendar(ticker="AAPL", report_date=_midnight_utc(today + timedelta(days=3)), time_of_day="bmo"))
        s.add(EarningsCalendar(ticker="AAPL", report_date=_midnight_utc(today + timedelta(days=40))))
        s.add(EarningsCalendar(ticker="XOM", report_date=_midnight_utc(today + timedelta(days=8))))  # > 7 days
        s.add(EarningsCalendar(ticker="MSFT", report_date=_midnight_utc(today + timedelta(days=1))))  # not held
        s.add(EarningsCalendar(ticker="AAPL", report_date=_midnight_utc(yday)))  # already reported

    d = intel.digest()
    assert d["day_pnl"] == 1000.0 and d["day_pnl_pct"] == 1.0
    # Both sessions have a SPY bar, so the benchmark is close-to-close
    # (498 → 500), not the snapshots' marks (500 → 502.5).
    assert d["spy_day_pct"] == 0.4 and d["vs_spy_pts"] == 0.6
    assert d["top_driver"] == {"symbol": "AAPL", "pnl_usd": -400.0, "pct": -2.0}
    assert d["top_mover"] == {"symbol": "NVDA", "day_pct": 10.0}
    assert d["upcoming"] == [
        {"symbol": "NVDA", "date": today.isoformat(), "time_of_day": "amc", "days": 0},
        {"symbol": "AAPL", "date": (today + timedelta(days=3)).isoformat(), "time_of_day": "bmo", "days": 3},
    ]
    assert d["inception"] == {"bot_pct": 1.0, "spy_pct": 0.5, "alpha_pts": 0.5}
    assert "ahead" in d["headline"] and 3 <= len(d["bullets"]) <= 5
    assert any(b.startswith("AAPL drove the day") for b in d["bullets"])


def test_attribution_brinson_lite_sources_and_sleeves():
    now = datetime.now(timezone.utc)
    start_day = (now - timedelta(days=30)).astimezone(NY).date()
    yday = metrics.today_ny(now) - timedelta(days=1)
    with SessionLocal.begin() as s:
        s.add(PortfolioSnapshot(at=now - timedelta(days=29), equity=98_000, cash=50_000, buying_power=0, spy_close=490))
        s.add(PortfolioSnapshot(at=now, equity=100_000, cash=50_000, buying_power=0, spy_close=500))
        for sym, a, b in (("NVDA", 100.0, 110.0), ("XLK", 100.0, 105.0), ("SPY", 100.0, 102.0)):
            s.add(PriceHistory(ticker=sym, trade_date=_midnight_utc(start_day - timedelta(days=1)), close=a))
            s.add(PriceHistory(ticker=sym, trade_date=_midnight_utc(yday), close=b))
        s.add(_pos("NVDA", 100, 80, 110, opened=now - timedelta(days=60)))  # 11% of equity
        s.add(_trade("NVDA", "buy", 100, 80, now - timedelta(days=60)))     # NULL sleeve = llm, still open
        s.add(_trade("AMD", "buy", 10, 100, now - timedelta(days=20), sleeve="loop"))
        s.add(_trade("AMD", "sell", 10, 120, now - timedelta(days=5), sleeve="desk"))  # +$200 → buyer's sleeve
        s.add(_trade("MSFT", "buy", 5, 100, now - timedelta(days=100)))
        s.add(_trade("MSFT", "sell", 5, 90, now - timedelta(days=50)))      # exited before the window
        s.add(Signal(ticker="AMD", kind="politician", source="Pelosi", direction="buy", as_of=now - timedelta(days=22)))

    a = intel.attribution(30)
    tech = next(r for r in a["by_sector"] if r["sector"] == "Tech")
    assert tech["weight"] == 11.0 and tech["return_pct"] == 10.0
    assert tech["bench_symbol"] == "XLK" and tech["bench_return_pct"] == 5.0
    assert tech["allocation"] == pytest.approx(0.33) and tech["selection"] == pytest.approx(0.55)
    assert tech["total"] == pytest.approx(0.88)
    cash = next(r for r in a["by_sector"] if r["sector"] == "Cash")
    assert cash["weight"] == 50.0 and cash["allocation"] == pytest.approx(-1.0)
    assert a["totals"]["pnl"] == 2000.0 and a["totals"]["spy_return_pct"] == 2.0
    assert a["totals"]["return_pct"] == pytest.approx(2.04, abs=0.01)
    # The rows always reconcile to the active return (residual = trading).
    active = a["totals"]["return_pct"] - a["totals"]["spy_return_pct"]
    assert sum(r["total"] for r in a["by_sector"]) == pytest.approx(active, abs=0.01)
    assert a["by_sector"][-1]["weight"] is None
    assert a["by_source"] == [{"source": "politician", "trades": 1, "realized_pnl": 200.0, "win_rate": 100.0}]
    sl = {r["sleeve"]: r for r in a["by_sleeve"]}
    assert sl["loop"] == {"sleeve": "loop", "trades": 1, "realized_pnl": 200.0, "unrealized_pnl": 0.0}
    assert sl["desk"]["trades"] == 1 and sl["desk"]["realized_pnl"] == 0.0
    assert sl["llm"]["unrealized_pnl"] == 3000.0 and sl["llm"]["realized_pnl"] == 0.0


def test_drift_flags_cash_and_sector_breaches_and_records_events():
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as s:
        s.add(PortfolioSnapshot(at=now, equity=100_000, cash=5_000, buying_power=5_000, spy_close=500))
        for t in ("XOM", "CVX", "COP"):  # 3 × 10% Energy = 30% > 25% cap
            s.add(_pos(t, 100, 100, 100, opened=now - timedelta(days=3)))
    checks = {c["id"]: c for c in intel.drift()["checks"]}
    assert checks["cash"]["status"] == "breach" and checks["cash"]["severity"] == 3
    assert checks["sector"]["status"] == "breach" and set(checks["sector"]["symbols"]) == {"XOM", "CVX", "COP"}
    assert "Energy 30.0%" in checks["sector"]["detail"]
    assert checks["stops"]["status"] == "breach"       # no broker stop, scheduler not syncing
    assert checks["thesis"]["status"] == "breach"      # no buy decision on record
    assert checks["name_count"]["status"] == "watch"   # 3 < 8
    assert checks["position_size"]["status"] == "watch"  # 10% > 5% neutral cap, not > 2×
    assert checks["holding_period"]["status"] == "ok" and checks["bond_etf"]["status"] == "ok"

    n = intel.record_drift_events()
    assert n == sum(c["status"] != "ok" for c in checks.values())
    with SessionLocal() as s:
        evs = s.scalars(select(AgentEvent).where(AgentEvent.kind == "drift")).all()
    assert len(evs) == n
    cash_ev = next(e for e in evs if e.payload["check"] == "cash")
    assert cash_ev.severity == 3 and "Cash reserve" in cash_ev.title and cash_ev.source == "system"

    assert intel.record_drift_events() == 0  # unchanged findings are not re-raised the next day
    with SessionLocal.begin() as s:          # ...a changed one is
        s.add(_pos("SLB", 100, 100, 100, opened=now - timedelta(days=3)))
    assert intel.record_drift_events() >= 1

    from bot.llm import prompts              # midday, the sell window, is told about breaches
    midday = prompts.user_prompt_for("midday")
    assert "Rulebook audit" in midday and "Sector concentration" in midday and "log_decision" in midday
    assert "Rulebook audit" not in prompts.user_prompt_for("close")


def test_day_pnl_prices_shares_bought_today_from_their_fill(client, monkeypatch):
    import api.main as main_api
    from bot.db import Trade
    monkeypatch.setattr(main_api, "_alpaca", lambda: (_ for _ in ()).throw(RuntimeError("offline")))
    now = datetime.now(timezone.utc)
    today = now.astimezone(NY).date()
    with SessionLocal.begin() as s:
        _series(s, "NVDA", [98.0, 100.0], today - timedelta(days=1))
        s.add(PortfolioSnapshot(at=now, equity=100_000, cash=10_000, buying_power=0, spy_close=500.0))
        s.add(_pos("NVDA", 10, 90, 105))
        for status, dry in (("filled", False), ("canceled", False), ("filled", True)):  # only the first is real
            s.add(Trade(ticker="NVDA", side="buy", qty=4, price=103.0, notional=412.0, status=status,
                        dry_run=dry, submitted_at=now, filled_at=now))
    # 6 shares held overnight made 5 each, the 4 bought at 103 made 2 each.
    brief = client.get("/terminal/brief").json()
    assert next(i["text"] for i in brief["items"] if i["kind"] == "perf").startswith("Book +$38 ")
    assert intel.digest()["top_driver"]["pnl_usd"] == 38.0
    lot = {"qty": 4.0, "avg": 103.0}
    assert all("sleeve" in t for t in client.get("/trades").json())  # the blotter's SRC label
    assert client.get("/positions").json()[0]["bought_today"] == lot
    # The security page matches the buys to its quote's session: that is still
    # yesterday here, and today once today's bar is in.
    assert client.get("/terminal/security/NVDA").json()["position"]["bought_today"] is None
    with SessionLocal.begin() as s:
        _series(s, "NVDA", [105.0], today)
    assert client.get("/terminal/security/NVDA").json()["position"]["bought_today"] == lot


def test_security_day_pnl_keeps_the_last_sessions_buys_at_the_weekend(client):
    from bot.db import Trade
    at = datetime.now(timezone.utc) - timedelta(days=2)
    day = at.astimezone(NY).date()
    with SessionLocal.begin() as s:
        _series(s, "NVDA", [720.0, 731.0], day)
        s.add(PortfolioSnapshot(at=at, equity=100_000, cash=10_000, buying_power=0, spy_close=500.0))
        s.add(_pos("NVDA", 10, 730, 731))
        s.add(Trade(ticker="NVDA", side="buy", qty=10, price=730.0, notional=7300.0, status="filled",
                    dry_run=False, submitted_at=at, filled_at=at))
    assert client.get("/terminal/security/NVDA").json()["position"]["bought_today"] == {"qty": 10.0, "avg": 730.0}


def test_monitor_vix_history_has_one_value_per_session(client):
    from bot.db import MarketRegime
    fri = datetime(2026, 12, 18, 22, 20, tzinfo=timezone.utc)
    with SessionLocal.begin() as s:
        for i, (vix, day) in enumerate([(19.0, "2026-12-17"), (17.4, "2026-12-18"), (17.4, "2026-12-18"), (17.4, "2026-12-18")]):
            s.add(MarketRegime(as_of=fri + timedelta(days=i - 1), vix=vix, regime_label="neutral", meta={"vix_date": day}))
    vix = client.get("/terminal/monitor").json()["vix"]
    assert vix["last"] == 17.4 and vix["spark"] == [19.0, 17.4]


def test_finished_sessions_are_benchmarked_on_spy_closes_and_today_on_the_live_mark(client):
    from bot import performance
    # The last finished Tue-Wed-Thu: the brief reads bars from its last 20 days.
    today = datetime.now(NY).date()
    thu = today - timedelta(days=(today.weekday() - 3) % 7 or 7)
    tue, wed = thu - timedelta(days=2), thu - timedelta(days=1)
    at = lambda d, h: datetime(d.year, d.month, d.day, h, tzinfo=timezone.utc)  # noqa: E731
    with SessionLocal.begin() as s:
        _series(s, "SPY", [720.0, 730.0], wed)  # bars for Tue and Wed; Thu's isn't in yet
        # The snapshot marks are the IEX-midpoint kind: 3% off the close either way.
        s.add(PortfolioSnapshot(at=at(tue, 21), equity=100_000, cash=10_000, buying_power=0, spy_close=700.0))
        s.add(PortfolioSnapshot(at=at(wed, 21), equity=101_000, cash=10_000, buying_power=0, spy_close=760.0))
        s.add(PortfolioSnapshot(at=at(thu, 15), equity=102_000, cash=10_000, buying_power=0, spy_close=737.3))
        # SPY is held and marked today: the brief must compare the book with
        # SPY's move today (737.3 / 730), not Wednesday's bar (730 / 720).
        s.add(Position(ticker="SPY", qty=10, avg_cost=700, market_price=737.3, market_value=7373,
                       unrealized_pnl=373, peak_price=740, opened_at=at(tue, 15), updated_at=at(thu, 15)))
    with SessionLocal() as s:
        assert performance.daily_equity_vs_spy(s) == [(tue, 100_000, 720.0), (wed, 101_000, 730.0), (thu, 102_000, 737.3)]
        assert [d[2] for d in intel.term._daily_snapshots(s)] == [720.0, 730.0, 737.3]
    brief = client.get("/terminal/brief").json()
    book = 10 * (737.3 - 730.0) / 102_000
    assert brief["rel_spy_1d"] == pytest.approx(book - 0.01, abs=1e-5)
    assert "vs SPY +1.00%" in next(i["text"] for i in brief["items"] if i["kind"] == "perf")


def test_regime_reads_the_same_day_vix_when_yahoo_has_it(monkeypatch):
    from bot.signals import regime
    fred = [("2026-11-03", 20.8), ("2026-11-04", 16.6)]  # FRED posts a close the next morning
    monkeypatch.setattr(regime, "_fred_latest", lambda sid, **kw: fred if sid == "VIXCLS" else [])
    monkeypatch.setattr(regime, "_yahoo_vix", lambda: [("2026-11-04", 16.6), ("2026-11-05", 28.2)])
    assert regime.compute_today()["vix"] == 28.2
    monkeypatch.setattr(regime, "_yahoo_vix", lambda: [])  # Yahoo down: FRED alone still works
    assert regime.compute_today()["vix"] == 16.6


def test_drift_watch_levels_and_synthetic_protection():
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as s:
        s.add(PortfolioSnapshot(at=now, equity=100_000, cash=9_000, buying_power=9_000))
        s.add(JobRun(job_name="sync_account", started_at=now - timedelta(minutes=3), status="ok"))
        s.add(_pos("AAPL", 10, 100, 100, opened=now - timedelta(days=70)))
        s.add(_pos("AGG", 10, 100, 100, opened=now - timedelta(days=5)))
        s.add(Decision(ticker="AAPL", action="buy", composite_score=0, reason="x" * 130, at=now - timedelta(days=70)))
        s.add(Decision(ticker="AGG", action="manual_buy", composite_score=0, reason="rates view", at=now))
    checks = {c["id"]: c for c in intel.drift()["checks"]}
    assert checks["cash"]["status"] == "watch"          # 9%: above the 8% floor, inside the 2-pt buffer
    assert checks["stops"]["status"] == "ok"            # fresh sync + live mode = synthetic stops
    assert checks["thesis"]["status"] == "watch" and set(checks["thesis"]["symbols"]) == {"AAPL", "AGG"}
    assert checks["holding_period"]["status"] == "watch" and checks["holding_period"]["symbols"] == ["AAPL"]
    assert checks["bond_etf"]["status"] == "watch" and checks["bond_etf"]["symbols"] == ["AGG"]


def test_timeline_lanes_and_date_only_earnings():
    now = datetime.now(timezone.utc)
    today = metrics.today_ny(now)
    with SessionLocal.begin() as s:
        s.add(_pos("AAPL", 1, 100, 100))
        s.add(EarningsCalendar(ticker="AAPL", report_date=_midnight_utc(today + timedelta(days=2)), time_of_day="bmo"))
        s.add(EarningsCalendar(ticker="MSFT", report_date=_midnight_utc(today - timedelta(days=1))))  # past
        s.add(EarningsCalendar(ticker="ZZZZ", report_date=_midnight_utc(today + timedelta(days=1))))  # unwatched
        s.add(Signal(ticker="NVDA", kind="politician", source="Pelosi", direction="buy", amount=50_000,
                     as_of=now - timedelta(days=3)))
        s.add(Signal(ticker="NVDA", kind="politician", source="Old", direction="buy", as_of=now - timedelta(days=30)))
    events.record("alert", "alert:1", "NVDA RSI under 30", symbol="NVDA", severity=2)
    events.record("order", "execute", "BUY NVDA")  # not a rule fire

    t = intel.timeline(days=10)
    lanes = defaultdict(list)
    for it in t["items"]:
        lanes[it["lane"]].append(it)
    earn = lanes["earnings"]
    assert [i["symbol"] for i in earn] == ["AAPL"]
    assert earn[0]["date"] == (today + timedelta(days=2)).isoformat() and earn[0]["all_day"]
    assert datetime.fromisoformat(earn[0]["at"]).astimezone(NY).date() == today + timedelta(days=2)
    assert earn[0]["severity"] == 2 and "before open" in earn[0]["detail"]
    assert [i["title"] for i in lanes["filings"]] == ["Pelosi bought NVDA"]
    assert [i["title"] for i in lanes["rules"]] == ["NVDA RSI under 30"]
    assert lanes["routines"]
    assert all(datetime.fromisoformat(i["at"]).astimezone(NY).weekday() < 5 for i in lanes["routines"])
    ats = [datetime.fromisoformat(i["at"]) for i in t["items"]]
    assert ats == sorted(ats)


def test_screen_filters_rank_and_reasons():
    now = datetime.now(timezone.utc)
    yday = metrics.today_ny(now) - timedelta(days=1)
    with SessionLocal.begin() as s:
        _series(s, "AAPL", [100.0 + 2 * i for i in range(30)], yday)    # strong uptrend
        _series(s, "MSFT", [100.0 + i % 2 for i in range(30)], yday)    # flat chop
        _series(s, "NVDA", [200.0 - 3 * i for i in range(30)], yday)    # straight down → RSI 0
        s.add(Signal(ticker="NVDA", kind="politician", source="Pelosi", direction="buy", as_of=now - timedelta(days=1)))

    out = intel.screen([{"metric": "rsi14", "op": "<", "value": 30}])
    assert [r["symbol"] for r in out["results"]] == ["NVDA"]
    nv = out["results"][0]
    assert nv["name"] == "Nvidia" and nv["sector"] == "Tech" and nv["politician_buys"] == 1
    assert nv["reasons"][0].startswith("rsi14 0 < 30")
    assert any(r.startswith("politician_buys_7d 1, top") for r in nv["reasons"])  # default rank term

    # Only names with bars pass rsi14 >= 0; rank by 20-day momentum.
    ranked = intel.screen([{"metric": "rsi14", "op": ">=", "value": 0}],
                          [{"metric": "ret_20d_pct", "weight": 1, "direction": "high"}])
    assert [r["symbol"] for r in ranked["results"]] == ["AAPL", "MSFT", "NVDA"]
    sc = [r["score"] for r in ranked["results"]]
    assert sc == sorted(sc, reverse=True) and sc[0] > sc[1] > sc[2]
    low = intel.screen([{"metric": "rsi14", "op": ">=", "value": 0}],
                       [{"metric": "ret_20d_pct", "direction": "low"}])
    assert low["results"][0]["symbol"] == "NVDA"


def test_screen_api_validates_metric_ids(client):
    bad = client.post("/intel/screen", json={"filters": [{"metric": "pe_ratio", "op": "<", "value": 20}]})
    assert bad.status_code == 400 and "unknown metric" in bad.json()["detail"]
    assert client.post("/intel/screen", json={"filters": [{"metric": "rsi14", "op": "~", "value": 1}]}).status_code == 400
    assert client.post("/intel/screen", json={"rank_by": [{"metric": "nope"}]}).status_code == 400
    assert client.post("/intel/screen", json={"rank_by": [{"metric": "rsi14", "direction": "up"}]}).status_code == 400
    assert client.post("/intel/screen", json={"universe": "mars"}).status_code == 400
    ok = client.post("/intel/screen", json={"filters": [{"metric": "ret_20d", "op": ">", "value": 0}],
                                            "universe": "held"})
    assert ok.status_code == 200 and ok.json()["filters_used"][0]["metric"] == "ret_20d_pct"


def test_desk_intel_tools_contract():
    from bot.llm import chat_tools_intel
    from bot.llm.chat_tools import ChatContext, ToolError

    tools = {t.name: t for t in chat_tools_intel.tools()}
    assert set(tools) == {"get_digest", "get_attribution", "get_drift_report", "get_timeline", "screen_stocks"}
    assert not any(t.write for t in tools.values())
    ctx = ChatContext(emit=lambda e: None)
    with pytest.raises(ToolError):
        tools["screen_stocks"].run({"filters": [{"metric": "pe", "op": "<", "value": 1}]}, ctx)
    as_string = tools["screen_stocks"].run({"filters": '[{"metric": "rsi14", "op": "<", "value": 30}]'}, ctx)
    assert as_string["filters_used"] == [{"metric": "rsi14", "op": "<", "value": 30.0}]
    tl = tools["get_timeline"].run({"lanes": ["routines"], "days": 14}, ctx)
    assert 0 < len(tl["items"]) <= 5 and {i["lane"] for i in tl["items"]} == {"routines"}
