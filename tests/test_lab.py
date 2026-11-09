"""Research lab: routine replay, the daily-bar backtester, virtual sleeves,
and the MCP server (which must only ever QUEUE trades)."""
from __future__ import annotations

import io
import json
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from bot import lab
from bot.db import LLMRun, PortfolioSnapshot, Position, PriceHistory, Proposal, SessionLocal, Trade
from bot.llm import chat_tools  # noqa: F401 — import order: the registry pulls in chat_tools_lab
from bot import mcp_server
from tests.test_tools_trust_boundary import THESIS

RUN_AT = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)  # Mon 09:30 ET


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def seed_bars(ticker: str, closes: list[float], start: date = date(2024, 1, 1), opens: list[float] | None = None) -> list[date]:
    days = _weekdays(start, len(closes))
    with SessionLocal.begin() as s:
        for i, (d, c) in enumerate(zip(days, closes)):
            s.add(PriceHistory(ticker=ticker, trade_date=datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
                               close=c, open=opens[i] if opens else None))
    return days


def add_trade(ticker, side, qty, price, at, *, sleeve=None, status="filled", dry_run=False):
    with SessionLocal.begin() as s:
        s.add(Trade(ticker=ticker, side=side, qty=qty, price=price, notional=qty * price,
                    submitted_at=at, status=status, dry_run=dry_run, sleeve=sleeve))


def add_run(**kw) -> int:
    with SessionLocal.begin() as s:
        r = LLMRun(routine=kw.pop("routine", "execute"), started_at=RUN_AT,
                   finished_at=RUN_AT + timedelta(minutes=5), status="ok", model="test", **kw)
        s.add(r)
        s.flush()
        return r.id


@pytest.fixture
def client():
    from api.main import app
    return TestClient(app, base_url="http://127.0.0.1:8765")


# ---------------------------------------------------------------- replay


def test_replay_with_transcript_trades_book_and_outcomes():
    transcript = [
        {"i": 0, "turn": 1, "kind": "text", "at": RUN_AT.isoformat(), "text": "Looking at AAPL"},
        {"i": 1, "turn": 1, "kind": "tool", "at": RUN_AT.isoformat(), "name": "place_buy",
         "args": {"symbol": "AAPL", "notional_usd": 1000}, "ok": True, "ms": 12.0, "result": {"order_id": "o1"}},
    ]
    rid = add_run(transcript=transcript, tool_trace=[{"name": "place_buy", "args": {}, "ok": True, "ms": 12.0}],
                  tool_calls=1, summary="bought AAPL")
    add_trade("MSFT", "buy", 4, 50.0, RUN_AT - timedelta(days=3))           # before: the book
    add_trade("AAPL", "buy", 10, 100.0, RUN_AT + timedelta(minutes=2), sleeve="llm")
    add_trade("TSLA", "buy", 1, 300.0, RUN_AT + timedelta(minutes=3), sleeve="desk")  # not the routine's
    with SessionLocal.begin() as s:
        s.add(PortfolioSnapshot(at=RUN_AT - timedelta(hours=1), equity=100_000, cash=50_000, buying_power=1))
        s.add(PortfolioSnapshot(at=RUN_AT + timedelta(hours=1), equity=1, cash=1, buying_power=1))
    seed_bars("AAPL", [95, 96, 97, 98, 100, 104, 108, 109, 110], start=date(2026, 9, 29))
    seed_bars("MSFT", [55] * 9, start=date(2026, 9, 29))

    out = lab.replay(rid)
    assert out["run"]["has_transcript"] and out["steps"] == transcript
    assert [t["symbol"] for t in out["trades"]] == ["AAPL"]
    bb = out["book_before"]
    assert bb["equity"] == 100_000 and bb["cash"] == 50_000
    assert bb["positions"] == [{"symbol": "MSFT", "qty": 4, "avg_cost": 50.0, "price": 55.0, "value": 220.0}]
    (o,) = out["outcomes"]
    assert o["symbol"] == "AAPL" and o["side"] == "buy" and o["via"] == "trade"
    assert o["price_then"] == 100.0 and o["price_now"] == 110.0 and o["change_pct"] == 10.0
    assert o["days"] == 4  # Mon 10-05 → Fri 10-09


def test_replay_falls_back_to_tool_trace_and_proposals():
    rid = add_run(transcript=None, summary="queued NVDA",
                  tool_trace=[{"name": "get_portfolio", "args": {}, "ok": True, "ms": 3.0},
                              {"name": "place_buy", "args_summary": {"symbol": "NVDA"}, "ok": True, "ms": 9.0}])
    with SessionLocal.begin() as s:
        s.add(Proposal(created_at=RUN_AT + timedelta(minutes=1), expires_at=RUN_AT + timedelta(hours=7),
                       source="execute", side="buy", symbol="NVDA", args={}, review={"est_price": 50.0}))
    seed_bars("NVDA", [48, 50, 55], start=date(2026, 10, 5))

    out = lab.replay(rid)
    assert out["run"]["steps_source"] == "tool_trace" and not out["run"]["has_transcript"]
    assert [s["name"] for s in out["steps"] if s["kind"] == "tool"] == ["get_portfolio", "place_buy"]
    assert out["steps"][1]["args"] == {"symbol": "NVDA"}
    assert out["steps"][-1] == {"i": 2, "turn": None, "kind": "text", "at": out["run"]["finished_at"],
                                "text": "queued NVDA"}
    (o,) = out["outcomes"]
    assert o["via"] == "proposal" and o["price_then"] == 50.0 and o["change_pct"] == 10.0
    assert out["book_before"]["equity"] is None and out["book_before"]["positions"] == []

    runs = lab.runs()
    assert runs[0]["id"] == rid and runs[0]["has_transcript"] is False


def test_lab_endpoints_survive_an_empty_database(client):
    assert client.get("/lab/runs").json() == {"runs": []}
    assert client.get("/lab/sleeves").json() == {"sleeves": []}
    assert client.get("/lab/runs/999/replay").status_code == 404
    r = client.post("/lab/backtest", json={"strategy": {"type": "buy_hold"}})
    assert r.status_code == 200 and r.json()["equity_curve"] == [] and r.json()["stats"]["trades"] == 0


# ---------------------------------------------------------------- backtest


def test_backtest_signal_on_last_bar_cannot_trade():
    days = seed_bars("AAA", [100.0] * 29 + [50.0])
    rule = {"type": "rule", "condition": {"all": [{"metric": "price", "op": "<", "value": 60}]}}
    out = lab.backtest(rule, start=days[0], end=days[-1], symbols=["AAA"])
    assert out["stats"]["trades"] == 0 and out["trades"] == []
    assert out["equity_curve"][-1]["equity"] == 100_000

    # One bar earlier the same signal does trade — at the next (last) bar.
    days = seed_bars("BBB", [100.0] * 28 + [50.0, 52.0], opens=[100.0] * 29 + [51.0])
    out = lab.backtest(rule, start=days[0], end=days[-1], symbols=["BBB"])
    (t,) = out["trades"]
    assert t["entry_date"] == days[-1].isoformat() and t["open"]
    assert t["entry_price"] == pytest.approx(51.0 * 1.0005, abs=1e-4)


def test_buy_hold_tracks_underlying_minus_slippage():
    closes = [100 + i for i in range(60)]
    opens = [c - 0.5 for c in closes]
    days = seed_bars("AAA", closes, opens=opens)
    seed_bars("SPY", [400.0] * 59 + [440.0])
    out = lab.backtest({"type": "buy_hold"}, start=days[0].isoformat(), end=days[-1].isoformat(),
                       symbols=["AAA"], capital=10_000)
    expected = (closes[-1] / (opens[1] * 1.0005) - 1) * 100  # decided day 1, filled day 2's open
    assert out["stats"]["total_return_pct"] == pytest.approx(expected, abs=0.01)
    assert out["stats"]["spy_return_pct"] == 10.0
    assert out["equity_curve"][-1]["benchmark"] == 11_000
    assert out["stats"]["max_drawdown_pct"] == 0.0 and out["stats"]["trades"] == 1


def test_sma_cross_enters_on_the_rise_and_exits_on_the_fall():
    closes = [200 - i for i in range(60)] + [141 + 2 * i for i in range(60)] + [259 - 3 * i for i in range(40)]
    days = seed_bars("AAA", closes)
    out = lab.backtest({"type": "sma_cross", "fast": 5, "slow": 20}, start=days[0], end=days[-1], symbols=["AAA"])
    (t,) = out["trades"]
    assert not t["open"]
    assert days[60] < date.fromisoformat(t["entry_date"]) < days[80]
    assert days[120] < date.fromisoformat(t["exit_date"]) < days[135]
    assert t["return_pct"] > 20 and out["stats"]["win_rate"] == 1.0


@pytest.mark.parametrize("strategy", [
    {"type": "moon"},
    {"type": "sma_cross", "fast": 50, "slow": 20},
    {"type": "rsi_reversion", "buy_below": 80, "sell_above": 20},
    {"type": "rule", "condition": {"all": [{"metric": "sentiment_24h", "op": ">", "value": 0}]}},
    {"type": "rule", "condition": {"all": [{"metric": "price", "op": "crosses_above", "value": 1}]}},
    {"type": "rule", "condition": {"all": []}},
    "nope",
])
def test_invalid_strategy_is_a_400(client, strategy):
    r = client.post("/lab/backtest", json={"strategy": strategy})
    assert r.status_code == 400 and r.json()["detail"]


def test_backtest_caps_the_work(client):
    r = client.post("/lab/backtest", json={"strategy": "buy_hold", "start": "2020-01-01", "end": "2026-01-01"})
    assert r.status_code == 400
    r = client.post("/lab/backtest", json={"strategy": "buy_hold", "symbols": [f"X{i}" for i in range(61)]})
    assert r.status_code == 400


# ---------------------------------------------------------------- sleeves


def test_sleeves_credit_fifo_pnl_to_the_buying_sleeve():
    d = datetime(2026, 10, 5, 15, 0, tzinfo=timezone.utc)
    add_trade("AAPL", "buy", 10, 100.0, d)                                    # NULL → llm
    add_trade("AAPL", "buy", 5, 110.0, d + timedelta(days=1), sleeve="desk")
    add_trade("AAPL", "sell", 12, 120.0, d + timedelta(days=2), sleeve="synthetic")
    add_trade("AAPL", "buy", 99, 1.0, d, sleeve="desk", dry_run=True)        # ignored
    add_trade("AAPL", "buy", 99, 1.0, d, sleeve="desk", status="canceled")   # ignored
    seed_bars("AAPL", [101, 112, 121, 124, 125], start=date(2026, 10, 5))
    with SessionLocal.begin() as s:
        s.add(Position(ticker="AAPL", qty=3, avg_cost=110, market_price=130, market_value=390,
                       unrealized_pnl=60, peak_price=130))

    by = {s["sleeve"]: s for s in lab.sleeves()}
    assert set(by) == {"llm", "desk", "synthetic"}
    assert by["llm"]["realized_pnl"] == 200.0 and by["llm"]["open_lots"] == 0
    assert by["desk"]["realized_pnl"] == 20.0 and by["desk"]["unrealized_pnl"] == 60.0
    assert by["synthetic"] == {**by["synthetic"], "trades": 1, "sells": 1, "buys": 0, "realized_pnl": 0.0}
    assert by["llm"]["curve"][0] == {"date": "2026-10-05", "value": 10.0}  # 10 × (101 − 100)
    assert by["llm"]["curve"][-1]["value"] == 200.0
    assert by["desk"]["curve"][-1] == {"date": "2026-10-09", "value": 65.0}  # 20 + 3 × (125 − 110)


# ---------------------------------------------------------------- Desk tools


def test_desk_lab_tools_are_read_only_and_trimmed():
    from bot.llm.chat_tools import REGISTRY, ChatContext, ToolError

    ctx = ChatContext(emit=lambda e: None)
    assert not any(REGISTRY[n].write for n in ("replay_run", "run_backtest", "get_sleeves"))
    rid = add_run(routine="midday", transcript=[{"i": 0, "turn": 1, "kind": "text", "text": "x" * 5000}])
    out = REGISTRY["replay_run"].run({"routine": "midday"}, ctx)
    assert out["run"]["id"] == rid and len(out["steps"][0]["text"]) == 400
    with pytest.raises(ToolError):
        REGISTRY["replay_run"].run({"run_id": 999}, ctx)

    days = seed_bars("AAA", [100 + i for i in range(80)])
    bt = REGISTRY["run_backtest"].run({"strategy": {"type": "buy_hold"}, "symbols": ["AAA"],
                                       "start": days[0].isoformat(), "end": days[-1].isoformat()}, ctx)
    assert bt["trade_count"] == 1 and len(bt["equity_curve_digest"]) <= 25
    assert bt["equity_curve_digest"][-1]["date"] == days[-1].isoformat()
    with pytest.raises(ToolError, match="unknown strategy"):
        REGISTRY["run_backtest"].run({"strategy": {"type": "moon"}}, ctx)
    assert ctx.changed is False


# ---------------------------------------------------------------- MCP


def _rpc(method, params=None, mid=1):
    return mcp_server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_mcp_propose_trade_queues_and_never_executes(fake, regime):
    fake.quotes["AAPL"] = 100.0
    init = _rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "test", "version": "0"}})["result"]
    assert init["serverInfo"]["name"] == "cromaz" and init["protocolVersion"] == "2025-06-18"
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert _rpc("ping")["result"] == {}

    names = {t["name"] for t in _rpc("tools/list")["result"]["tools"]}
    assert {"propose_trade", "review_trade", "get_portfolio", "replay_run", "run_backtest", "get_sleeves"} <= names
    assert not names & {"place_trade", "place_trades", "approve_proposal", "run_routine", "show_chart", "open_page"}

    res = _rpc("tools/call", {"name": "propose_trade", "arguments": {
        "side": "buy", "symbol": "AAPL", "notional_usd": 1000, "thesis": THESIS}})["result"]
    assert res["isError"] is False
    body = json.loads(res["content"][0]["text"])
    assert body["status"] == "queued"
    assert body["proposal"]["source"] == "mcp" and body["proposal"]["status"] == "pending"
    assert fake.mutations() == []
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Trade)) == 0
        assert s.scalar(select(func.count()).select_from(Proposal)) == 1


def test_mcp_errors(fake, regime):
    fake.quotes["AAPL"] = 100.0
    short = _rpc("tools/call", {"name": "propose_trade", "arguments": {
        "side": "buy", "symbol": "AAPL", "notional_usd": 1000, "thesis": "too short"}})["result"]
    assert short["isError"] is True and "thesis" in short["content"][0]["text"]
    assert _rpc("tools/call", {"name": "place_trade", "arguments": {}})["error"]["code"] == -32602
    assert _rpc("nope")["error"]["code"] == -32601
    ok = _rpc("tools/call", {"name": "get_sleeves", "arguments": {}})["result"]
    assert ok["isError"] is False and json.loads(ok["content"][0]["text"]) == {"sleeves": []}
    assert fake.mutations() == []


def test_mcp_stdio_framing(monkeypatch):
    stdin = io.TextIOWrapper(io.BytesIO(
        b'{"jsonrpc":"2.0","id":7,"method":"ping"}\n\nnot json\n'
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'), encoding="utf-8")
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    mcp_server.main()
    lines = [json.loads(x) for x in stdout.buffer.getvalue().decode().splitlines()]
    assert lines == [{"jsonrpc": "2.0", "id": 7, "result": {}},
                     {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}]
