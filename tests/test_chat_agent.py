"""The Desk agent loop, driven by scripted fake Ollama turns and a fake
registry: reads run immediately, writes park on a confirmation card, and
the loop resumes correctly after approve / decline. Plus the context budget
(cap / compact / out-of-window retry), the batch-trade card, and the live
market snapshot shape."""
from datetime import datetime, timedelta, timezone

import pytest

from bot.llm import chat_agent, chat_tools, ollama_client
from bot.llm.tools import ToolError
from bot.manual_trade import ManualTradeError


class FakeTurn:
    def __init__(self, text="", tool_calls=None, done_reason="stop"):
        self.text = text
        self.thinking = ""
        self.tool_calls = tool_calls or []
        self.done_reason = done_reason
        self.assistant_message = {"role": "assistant", "content": text}
        if self.tool_calls:
            self.assistant_message["tool_calls"] = [
                {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["args"]}}
                for c in self.tool_calls
            ]


def _script(monkeypatch, turns):
    it = iter(turns)

    def fake_chat(**kw):
        t = next(it)
        if kw.get("on_text") and t.text:
            kw["on_text"](t.text)
        return t

    monkeypatch.setattr(chat_agent.ollama, "chat", fake_chat)


@pytest.fixture
def fake_registry(monkeypatch):
    calls = []

    def describe(a):
        if not a.get("who"):
            raise ToolError("who is required")
        return f"Poke {a['who']}"

    def poke(a, ctx):
        calls.append(a)
        ctx.changed = True
        return {"ok": True}

    read = chat_tools.ChatTool("ping", "ping", {"type": "object", "properties": {}},
                               lambda a, ctx: {"pong": True}, lambda a: "Ping")
    write = chat_tools.ChatTool("poke", "poke", {"type": "object", "properties": {}},
                                poke, lambda a: "Poke", write=True, describe=describe)
    monkeypatch.setattr(chat_tools, "REGISTRY", {"ping": read, "poke": write})
    monkeypatch.setattr(chat_agent, "build_system_prompt", lambda: "sys")
    return calls


def _session():
    s = chat_agent.ChatSession(model="fake")
    s.messages.append({"role": "user", "content": "hi"})
    return s


def test_read_tool_runs_and_loop_ends(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(tool_calls=[{"id": "c1", "name": "ping", "args": {}}]), FakeTurn(text="done")])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    assert [e["t"] for e in events] == ["tool", "tool", "text"]
    assert events[-1]["d"] == "done"
    tool_msg = s.messages[-2]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c1" and '"pong": true' in tool_msg["content"]
    assert "invalidate" not in [e["t"] for e in events]  # reads never trigger a refresh


def test_write_tool_parks_then_runs_on_approval(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(tool_calls=[{"id": "c1", "name": "poke", "args": {"who": "AAPL"}}]), FakeTurn(text="poked")])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    assert s.pending is not None and events[-1]["t"] == "confirm" and events[-1]["summary"] == "Poke AAPL"
    assert fake_registry == []  # nothing executed before approval
    chat_agent.resolve_pending(s, True, events.append)
    assert fake_registry == [{"who": "AAPL"}] and s.pending is None
    kinds = [e["t"] for e in events]
    assert kinds[-2:] == ["text", "invalidate"]
    assert "poked" == [e for e in events if e["t"] == "text"][-1]["d"]


def test_declined_write_is_reported_to_the_model(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(tool_calls=[{"id": "c1", "name": "poke", "args": {"who": "AAPL"}}]), FakeTurn(text="ok, skipped")])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    chat_agent.resolve_pending(s, False, events.append)
    assert fake_registry == []
    declined = [m for m in s.messages if m.get("role") == "tool"][-1]
    assert "declined" in declined["content"]
    assert "invalidate" not in [e["t"] for e in events]


def test_invalid_write_args_never_open_a_card(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(tool_calls=[{"id": "c1", "name": "poke", "args": {}}]), FakeTurn(text="need a name")])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    assert s.pending is None and "confirm" not in [e["t"] for e in events]
    err = [m for m in s.messages if m.get("role") == "tool"][-1]
    assert "who is required" in err["content"]


def test_abandon_pending_closes_dangling_calls(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(tool_calls=[{"id": "c1", "name": "poke", "args": {"who": "X"}},
                                              {"id": "c2", "name": "ping", "args": {}}])])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    chat_agent.abandon_pending(s)
    ids = [m["tool_call_id"] for m in s.messages if m.get("role") == "tool"]
    assert ids == ["c1", "c2"] and s.pending is None


def test_registry_shape_and_ollama_format():
    defs = chat_tools.definitions()
    assert len(defs) >= 20
    for d in defs:
        assert set(d) == {"name", "description", "parameters"}
        assert d["parameters"]["type"] == "object"
    for t in chat_tools.REGISTRY.values():
        assert not t.write or t.describe is not None
    ot = ollama_client.to_ollama_tools(defs)
    assert ot[0]["type"] == "function" and set(ot[0]["function"]) == {"name", "description", "parameters"}
    writes = {n for n, t in chat_tools.REGISTRY.items() if t.write}
    assert {"place_trade", "place_trades", "set_risk_appetite", "edit_strategy", "run_routine"} <= writes
    assert "get_market_snapshot" in chat_tools.REGISTRY and not chat_tools.REGISTRY["get_market_snapshot"].write


def test_edit_strategy_requires_a_unique_verbatim_match(tmp_path, monkeypatch):
    p = tmp_path / "strategy.md"
    p.write_text("rule one\nrule two\nrule one\n", encoding="utf-8")
    monkeypatch.setattr(chat_tools, "_STRATEGY_PATH", p)
    with pytest.raises(ToolError):
        chat_tools._strategy_edit({"mode": "replace", "old_text": "rule one", "new_text": "x"})  # ambiguous
    with pytest.raises(ToolError):
        chat_tools._strategy_edit({"mode": "replace", "old_text": "rule nine", "new_text": "x"})  # absent
    updated, summary = chat_tools._strategy_edit({"mode": "replace", "old_text": "rule two", "new_text": "rule 2"})
    assert "rule 2" in updated and updated.count("rule one") == 2 and "− rule two" in summary
    updated, _ = chat_tools._strategy_edit({"mode": "append", "new_text": "rule three"})
    assert updated.endswith("rule three\n")
    # run() writes atomically and leaves a .bak beside the file
    ctx = chat_tools.ChatContext(emit=lambda e: None)
    out = chat_tools._r_edit_strategy({"mode": "append", "new_text": "rule three"}, ctx)
    assert out["ok"] and ctx.changed and (tmp_path / "strategy.md.bak").read_text() == "rule one\nrule two\nrule one\n"
    assert p.read_text(encoding="utf-8").endswith("rule three\n")


# ---- context budget -------------------------------------------------------


def test_length_cut_turn_compacts_and_retries_once(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(done_reason="length"), FakeTurn(text="recovered")])
    s = _session()
    # Two fat tool results: the retry stubs the older one and keeps the newest.
    for cid in ("c0", "c1"):
        s.messages += [
            {"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function", "function": {"name": "ping", "arguments": {}}}]},
            {"role": "tool", "tool_name": "ping", "tool_call_id": cid, "content": "x" * 5000},
        ]
    events = []
    monkeypatch.setattr(chat_agent, "CHAT_TRANSCRIPT_MAX_CHARS", 12_000)
    chat_agent.run(s, events.append)
    kinds = [e["t"] for e in events]
    assert kinds == ["error", "text"] and events[-1]["d"] == "recovered" and "trimmed 1" in events[0]["message"]
    assert s.messages[2]["content"].startswith("[trimmed 5,000-char result of ping")
    assert s.messages[4]["content"] == "x" * 5000
    assert s.messages[-1]["content"] == "recovered"  # the empty cut turn was not appended


def test_second_length_cut_stops_with_a_clear_message(monkeypatch, fake_registry):
    _script(monkeypatch, [FakeTurn(done_reason="length"), FakeTurn(done_reason="length")])
    s, events = _session(), []
    chat_agent.run(s, events.append)
    assert [e["t"] for e in events] == ["error", "error"] and "twice" in events[-1]["message"]


def test_cap_output_keeps_tail_of_memory_content_and_cuts_blobs():
    mem = chat_agent.cap_output({"name": "research_log", "content": "old " * 100 + "NEWEST"}, cap=50)
    assert mem["truncated"] and mem["content"].endswith("NEWEST") and "trimmed" in mem["content"]
    blob = chat_agent.cap_output({"items": [{"title": "t" * 40}] * 50}, cap=200)
    assert isinstance(blob, str) and blob.startswith("{") and "truncated" in blob
    assert chat_agent.cap_output({"small": 1}, cap=200) == {"small": 1}


def test_compact_stubs_oldest_tool_outputs_and_keeps_structure():
    msgs = [{"role": "user", "content": "q"}]
    for i in range(4):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "ping", "arguments": {}}}]})
        msgs.append({"role": "tool", "tool_name": "ping", "tool_call_id": f"c{i}", "content": "y" * 1000})
    n = chat_agent.compact(msgs, budget=2600, keep_last=2)
    tools = [m for m in msgs if m["role"] == "tool"]
    assert n == 2 and [t["content"].startswith("[trimmed") for t in tools] == [True, True, False, False]
    assert len(msgs) == 9 and all(t["tool_call_id"] == f"c{i}" for i, t in enumerate(tools))
    assert chat_agent.compact(msgs, budget=2600, keep_last=2) == 0  # already fits; nothing re-stubbed


# ---- trades + market snapshot ----------------------------------------------


class FakeClient:
    def __init__(self, market_open=False, quotes=None):
        self._open = market_open
        self.quotes = quotes or {"AAPL": 200.0, "MSFT": 400.0, "XOM": 100.0}

    def market_is_open(self):
        return self._open

    def latest_quotes(self, syms):
        return {s: self.quotes[s] for s in syms if s in self.quotes}

    def daily_closes(self, symbol, limit=25):
        # 25 closes climbing 1/day (100 … 124); the newest is a *partial today* bar.
        today = datetime.now(timezone.utc).replace(hour=20)
        return [(today - timedelta(days=24 - i), 100.0 + i) for i in range(25)]


@pytest.fixture
def fake_book(monkeypatch):
    snap = {"equity": 100_000.0, "cash": 72_000.0, "buying_power": 144_000.0,
            "positions": [{"ticker": "XOM", "qty": 50.0, "avg_cost": 90.0, "market_price": 100.0,
                           "market_value": 5000.0, "unrealized_pnl": 500.0}]}
    monkeypatch.setattr(chat_tools.base, "_alpaca", lambda: FakeClient(market_open=False))
    monkeypatch.setattr(chat_tools.base, "_portfolio_snapshot", lambda c=None: snap)
    monkeypatch.setattr(chat_tools, "appetite_profile", lambda: {"position_pct_mult": 1.0})
    return snap


def test_place_trades_card_lists_every_order_totals_and_cash_after(fake_book):
    card = chat_tools._d_place_trades({"orders": [
        {"symbol": "AAPL", "side": "buy", "notional_usd": 20_000, "note": "AI capex"},
        {"symbol": "MSFT", "side": "buy", "notional_usd": 22_000},
        {"symbol": "XOM", "side": "sell", "qty": 50},
    ]})
    assert "1. BUY AAPL" in card and "2. BUY MSFT" in card and "3. SELL XOM" in card
    assert "≈ 100.0000 shares · $20,000.00 at ~$200.00" in card
    assert "3 orders: buy $42,000.00 · sell $5,000.00" in card
    assert "Cash $72,000.00 (72%) → ≈ $35,000.00 (35% of equity)" in card
    assert "above the bot's per-buy cap" in card          # 20k > 5% of 100k, flagged not blocked
    assert "Market is closed" in card                     # queued, never a stall
    assert "Note: AI capex" in card


def test_place_trades_rejects_bad_batches(fake_book):
    with pytest.raises(ToolError, match="duplicate"):
        chat_tools._d_place_trades({"orders": [{"symbol": "AAPL", "side": "buy", "notional_usd": 1},
                                               {"symbol": "AAPL", "side": "buy", "notional_usd": 2}]})
    with pytest.raises(ToolError, match="no position in MSFT"):
        chat_tools._d_place_trades({"orders": [{"symbol": "MSFT", "side": "sell", "qty": 1}]})
    with pytest.raises(ToolError, match="exceed buying power"):
        chat_tools._d_place_trades({"orders": [{"symbol": "AAPL", "side": "buy", "notional_usd": 200_000}]})
    with pytest.raises(ToolError, match="order 1"):
        chat_tools._d_place_trades({"orders": [{"symbol": "AAPL", "side": "buy"}]})  # no size
    with pytest.raises(ToolError, match="max 12"):
        chat_tools._d_place_trades({"orders": [{"symbol": f"T{i}", "side": "buy", "qty": 1} for i in range(13)]})
    with pytest.raises(ToolError, match="allow_after_hours=false"):
        chat_tools._d_place_trades({"orders": [{"symbol": "AAPL", "side": "buy", "qty": 1}], "allow_after_hours": False})


def test_place_trades_runs_every_order_and_reports_failures(fake_book, monkeypatch):
    placed = []

    def fake_manual_trade(**a):
        if a["symbol"] == "MSFT":
            raise ManualTradeError("Alpaca rejected order: not tradable")
        placed.append(a["symbol"])
        return {"qty": 1.0, "est_price": 200.0, "status": "submitted", "order_id": "o-" + a["symbol"]}

    monkeypatch.setattr(chat_tools, "manual_trade", fake_manual_trade)
    ctx = chat_tools.ChatContext(emit=lambda e: None)
    out = chat_tools._r_place_trades({"orders": [
        {"symbol": "AAPL", "side": "buy", "qty": 1}, {"symbol": "MSFT", "side": "buy", "qty": 1},
        {"symbol": "XOM", "side": "sell", "qty": 1},
    ]}, ctx)
    assert placed == ["AAPL", "XOM"] and ctx.changed
    assert out["submitted"] == 2 and out["failed"] == 1
    assert out["orders"][1]["ok"] is False and "not tradable" in out["orders"][1]["error"]
    assert out["orders"][0]["order_id"] == "o-AAPL"


def test_single_place_trade_queues_after_hours_by_default(fake_book):
    card = chat_tools._d_place_trade({"symbol": "AAPL", "side": "buy", "notional_usd": 1000})
    assert "Market is closed" in card and "BUY AAPL" in card
    assert chat_tools._trade_args({"symbol": "AAPL", "side": "buy", "qty": 1})["allow_after_hours"] is True


def test_market_snapshot_shape(monkeypatch):
    quotes = {s: 200.0 for g in chat_tools._SNAPSHOT_GROUPS.values() for s in g}
    monkeypatch.setattr(chat_tools.base, "_alpaca", lambda: FakeClient(market_open=True, quotes=quotes))
    monkeypatch.setattr(chat_tools.regime_mod, "latest", lambda: {"regime_label": "risk_on"})
    chat_tools._snapshot_cache.update(at=0.0, data=None)
    out = chat_tools._h_market_snapshot({}, chat_tools.ChatContext(emit=lambda e: None))
    assert out["market_open"] is True and out["regime"] == "risk_on"
    assert [r["symbol"] for r in out["index"]] == ["SPY", "QQQ", "DIA", "IWM"]
    spy = out["index"][0]
    # Today's partial bar (close 124) is skipped: 1d vs 123, 5d vs 119, 20d vs 104.
    assert spy["last"] == 200.0
    assert spy["chg_1d"] == round(200 / 123 - 1, 4) and spy["chg_5d"] == round(200 / 119 - 1, 4)
    assert spy["chg_20d"] == round(200 / 104 - 1, 4)
    assert out["sector_breadth_1d"] == "11 of 11 sectors up" and len(out["sectors_best_to_worst_1d"]) == 11
    assert chat_tools._h_market_snapshot({}, chat_tools.ChatContext(emit=lambda e: None)) is out  # cached
