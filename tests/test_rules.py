"""Alerts, Loops and brief triggers. The DSL is validated before anything
is stored (the Desk card shows the compiled rule), and Loop orders go
through the real tools.py handlers — caps, PAUSE and the approval queue are
the handlers' job, never the evaluator's."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bot import control, rules
from bot.db import AgentEvent, Decision, MarketRegime, Proposal, Rule, SessionLocal, Trade
from bot.llm.tools import ToolError
from tests.conftest import utcnow

PRICE_BELOW_120 = {"all": [{"metric": "price", "symbol": "nvda", "op": "<", "value": 120}]}
BUY_NVDA = {"side": "buy", "symbol": "NVDA", "notional_usd": 1000}


def _events(kind=None, source=None):
    with SessionLocal() as s:
        q = select(AgentEvent).order_by(AgentEvent.id)
        if kind:
            q = q.where(AgentEvent.kind == kind)
        if source:
            q = q.where(AgentEvent.source == source)
        return s.scalars(q).all()


def _rule(rid):
    with SessionLocal() as s:
        return s.get(Rule, rid)


def _only_rule_id():
    with SessionLocal() as s:
        return s.scalars(select(Rule.id)).one()


def _age_fire(rid, minutes):
    with SessionLocal.begin() as s:
        s.get(Rule, rid).last_fired_at = utcnow() - timedelta(minutes=minutes)


# --- validation + describe ---------------------------------------------------


@pytest.mark.parametrize("kind,cond,action,match", [
    ("alert", {"all": [{"metric": "rsi", "symbol": "NVDA", "op": "<", "value": 30}]}, None, "unknown metric"),
    ("alert", {"all": [{"metric": "price", "symbol": "NVDA", "op": "below", "value": 1}]}, None, "op must be"),
    ("alert", {"all": [{"metric": "price", "op": "<", "value": 1}]}, None, "symbol is required"),
    ("alert", {"all": [{"metric": "price", "symbol": "NVDA", "op": "<", "value": "cheap"}]}, None, "number"),
    ("alert", {"all": [{"metric": "regime", "op": "<", "value": "risk_off"}]}, None, "== or !="),
    ("alert", {"all": []}, None, "at least one clause"),
    ("alert", PRICE_BELOW_120, BUY_NVDA, "no action"),
    ("loop", PRICE_BELOW_120, None, "needs an action"),
    ("loop", PRICE_BELOW_120, {"side": "buy", "symbol": "NVDA"}, "notional_usd"),
    ("loop", PRICE_BELOW_120, {"side": "buy", "symbol": "NVDA", "notional_usd": 0}, "> 0"),
    ("loop", PRICE_BELOW_120, {"side": "sell", "symbol": "NVDA", "qty": -1}, "> 0"),
    ("loop", PRICE_BELOW_120, {"side": "hold", "symbol": "NVDA"}, "buy or sell"),
    ("brief", {"all": [{"metric": "spy_day_change_pct", "op": "<=", "value": -2}]}, {"side": "buy"}, "brief"),
])
def test_validation_rejects(kind, cond, action, match):
    with pytest.raises(rules.RuleError, match=match):
        rules.validate(kind, cond, action)


def test_validation_normalizes():
    cond, act, mode = rules.validate(
        "loop", {"metric": "price", "symbol": " nvda", "op": "≤", "value": "120"},
        {"side": "SELL", "symbol": "nvda", "qty": "ALL"}, "AUTO")
    assert cond == {"all": [{"metric": "price", "op": "<=", "symbol": "NVDA", "value": 120.0}]}
    assert act == {"side": "sell", "symbol": "NVDA", "qty": "all"} and mode == "auto"
    assert rules.validate("brief", [{"metric": "regime", "op": "==", "value": "RISK_OFF"}])[1] == {"brief": True}
    assert rules.normalize("brief", "b", [{"metric": "vix", "op": ">", "value": 30}],
                           cooldown_min=5)["cooldown_min"] == 60


def test_describe_plain_english():
    loop = {"kind": "loop", "mode": "approve", "action": BUY_NVDA, "condition": {"all": [
        {"metric": "price", "symbol": "NVDA", "op": "<=", "value": 120},
        {"metric": "rsi14", "symbol": "NVDA", "op": "<", "value": 30}]}}
    assert rules.describe(loop) == "When NVDA price ≤ $120 and RSI(14) < 30 → BUY $1,000 NVDA (APPROVE)"
    sell = {"kind": "loop", "mode": "auto", "once": True,
            "action": {"side": "sell", "symbol": "AAPL", "qty": "all"},
            "condition": {"all": [{"metric": "pnl_pct", "symbol": "AAPL", "op": "<=", "value": -8}]}}
    assert rules.describe(sell) == "When AAPL P/L vs cost ≤ -8% → SELL all AAPL (AUTO, once)"
    alert = {"kind": "alert", "condition": {"any": [{"metric": "vix", "op": "crosses_above", "value": 30},
                                                    {"metric": "regime", "op": "==", "value": "risk_off"}]}}
    assert rules.describe(alert) == "When VIX crosses above 30 or regime = risk_off → ALERT"


# --- alerts --------------------------------------------------------------------


def test_a_metric_outage_does_not_rearm_an_alert(monkeypatch):
    rid = rules.create("alert", "Regime turns risk-off", {"all": [{"metric": "regime", "op": "==", "value": "risk_off"}]})["id"]
    regime = {"regime": "risk_off"}
    monkeypatch.setattr(rules, "snapshot", lambda rs: {"symbol": {}, "portfolio": dict(regime)})
    assert rules.evaluate_all()["fired"] == 1
    _age_fire(rid, 60 * 24 * 30)
    regime["regime"] = None
    rules.evaluate_all()
    regime["regime"] = "risk_off"
    assert rules.evaluate_all()["fired"] == 0


def test_a_false_clause_rearms_even_when_another_has_no_data(monkeypatch):
    rules.create("alert", "Risk-off and bad news", {"all": [
        {"metric": "regime", "op": "==", "value": "risk_off"},
        {"metric": "sentiment_24h", "symbol": "NVDA", "op": "<", "value": 0}]}, cooldown_min=1)
    seen = {"regime": "risk_off", "sent": -0.5}
    monkeypatch.setattr(rules, "snapshot", lambda rs: {
        "symbol": {"NVDA": {"sentiment_24h": seen["sent"]}}, "portfolio": {"regime": seen["regime"]}})
    assert rules.evaluate_all()["fired"] == 1
    rid = _only_rule_id()
    _age_fire(rid, 60 * 24 * 30)
    seen.update(regime="neutral", sent=None)  # no news, but plainly not risk-off
    rules.evaluate_all()
    seen.update(regime="risk_off", sent=-0.5)
    assert rules.evaluate_all()["fired"] == 1


def test_a_day_change_alert_rearms_each_day(monkeypatch):
    rid = rules.create("alert", "Down 2%", {"all": [{"metric": "equity_day_change_pct", "op": "<", "value": -2}]},
                       cooldown_min=1)["id"]
    monkeypatch.setattr(rules, "snapshot", lambda rs: {"symbol": {}, "portfolio": {"equity_day_change_pct": -2.5}})
    assert rules.evaluate_all()["fired"] == 1
    assert rules.evaluate_all()["fired"] == 0
    _age_fire(rid, 60 * 24)  # the PC slept through the night: no check saw it clear
    assert rules.evaluate_all()["fired"] == 1


def test_alert_announces_a_condition_once_until_it_clears(fake):
    fake.quotes["NVDA"] = 110.0
    rid = rules.create("alert", "NVDA under 120", PRICE_BELOW_120, severity=2)["id"]
    assert rules.evaluate_all() == {"checked": 1, "fired": 1}
    assert rules.evaluate_all()["fired"] == 0  # cooling down
    evs = _events("alert")
    assert len(evs) == 1 and evs[0].source == f"alert:{rid}" and evs[0].symbol == "NVDA"
    assert evs[0].severity == 2 and "$110" in evs[0].detail
    r = _rule(rid)
    assert r.fire_count == 1 and r.last_checked_at and r.last_state["met"] is True
    _age_fire(rid, 61)
    assert rules.evaluate_all()["fired"] == 0  # still under 120: already said so
    fake.quotes["NVDA"] = 130.0
    rules.evaluate_all()
    fake.quotes["NVDA"] = 110.0
    assert rules.evaluate_all()["fired"] == 1  # cleared, then true again
    fake.quotes["NVDA"] = 130.0
    rules.evaluate_all()
    fake.quotes["NVDA"] = 110.0
    assert rules.evaluate_all()["fired"] == 0  # flapping inside the cooldown
    _age_fire(rid, 61)
    assert rules.evaluate_all()["fired"] == 1  # ...is announced late, not lost
    # A broker outage falls back to DB prices instead of failing the tick.
    fake.latest_quotes = lambda syms: (_ for _ in ()).throw(RuntimeError("down"))
    assert rules.evaluate_all() == {"checked": 1, "fired": 0}


def test_crosses_above_needs_a_prior_below_state(fake):
    rid = rules.create("alert", "NVDA through 120",
                       {"all": [{"metric": "price", "symbol": "NVDA", "op": "crosses_above", "value": 120}]},
                       cooldown_min=1)["id"]
    # No prior value → no cross; below → above crosses once; staying above doesn't.
    for px, fired in ((130.0, 0), (110.0, 0), (130.0, 1), (135.0, 0)):
        fake.quotes["NVDA"] = px
        if _rule(rid).last_fired_at:
            _age_fire(rid, 5)  # past the 1-min cooldown: only the cross logic decides
        assert rules.evaluate_all()["fired"] == fired, px
    assert _rule(rid).last_state["values"]["NVDA:price"] == 135.0


def test_once_marks_done(fake):
    fake.quotes["NVDA"] = 100.0
    rid = rules.create("alert", "one shot", PRICE_BELOW_120, once=True)["id"]
    rules.evaluate_all()
    assert _rule(rid).status == "done"
    assert rules.evaluate_all() == {"checked": 0, "fired": 0}
    assert len(_events("alert")) == 1


def test_no_active_rules_means_no_broker_call(fake):
    rid = rules.create("loop", "parked", PRICE_BELOW_120, BUY_NVDA)["id"]
    rules.set_status(rid, "paused")
    assert rules.evaluate_all() == {"checked": 0, "fired": 0}
    assert fake.calls == []


def test_portfolio_alert_needs_no_quote(fake):
    with SessionLocal.begin() as s:
        s.add(MarketRegime(as_of=utcnow(), vix=35.0, regime_label="risk_off"))
    rules.create("alert", "fear", {"all": [{"metric": "vix", "op": ">", "value": 30},
                                           {"metric": "regime", "op": "==", "value": "risk_off"}]})
    assert rules.evaluate_all()["fired"] == 1
    assert fake.calls == []


def test_one_broken_rule_does_not_stop_the_rest(fake):
    fake.quotes["NVDA"] = 100.0
    with SessionLocal.begin() as s:  # bypasses validation, like a hand-edited row
        s.add(Rule(kind="alert", name="broken", condition={"all": [{"metric": "price", "symbol": "NVDA"}]}))
    rules.create("alert", "fine", PRICE_BELOW_120)
    assert rules.evaluate_all()["fired"] == 1


# --- Loops ---------------------------------------------------------------------


def test_auto_loop_places_order_in_loop_sleeve(fake, regime):
    fake.quotes["NVDA"] = 100.0
    rid = rules.create("loop", "NVDA dip", PRICE_BELOW_120, BUY_NVDA, mode="auto",
                       source_text="buy a grand of NVDA under 120")["id"]
    assert rules.evaluate_all()["fired"] == 1
    assert [c[0] for c in fake.mutations()][0] == "submit_market"
    with SessionLocal() as s:
        t = s.scalars(select(Trade)).one()
        d = s.scalars(select(Decision)).one()
    assert t.sleeve == "loop" and t.ticker == "NVDA"
    assert f"Loop #{rid}" in d.reason and "buy a grand" in d.reason and len(d.reason) >= 120
    assert _events("order", f"loop:{rid}") and _events("loop", f"loop:{rid}")
    assert rules.evaluate_all()["fired"] == 0  # cooldown: one order, not one per tick


def test_approve_loop_queues_without_broker_mutation(fake, regime):
    fake.quotes["NVDA"] = 100.0
    rid = rules.create("loop", "NVDA dip", PRICE_BELOW_120, BUY_NVDA)["id"]  # default APPROVE
    rules.evaluate_all()
    assert fake.mutations() == []
    with SessionLocal() as s:
        p = s.scalars(select(Proposal)).one()
    assert p.status == "pending" and p.source == f"loop:{rid}" and p.symbol == "NVDA"
    assert "queued" in _events("loop")[0].title
    assert _rule(rid).fire_count == 1


def test_paused_loop_logs_one_refusal_then_stays_quiet(fake, regime):
    fake.quotes["NVDA"] = 100.0
    rid = rules.create("loop", "NVDA dip", PRICE_BELOW_120, BUY_NVDA, mode="auto")["id"]
    control.set_paused(True)
    rules.evaluate_all()
    rules.evaluate_all()
    checked = _events("checked", f"loop:{rid}")
    assert len(checked) == 1 and "refused" in checked[0].title and "PAUSED" in checked[0].detail
    assert fake.mutations() == [] and _rule(rid).fire_count == 0
    # Resumed: the still-armed Loop acts on the next check.
    control.set_paused(False)
    assert rules.evaluate_all()["fired"] == 1
    assert "refused_at" not in _rule(rid).last_state


def test_market_closed_loop_does_not_act(fake, regime):
    fake.quotes["NVDA"] = 100.0
    fake.is_open = False
    rid = rules.create("loop", "NVDA dip", PRICE_BELOW_120, BUY_NVDA, mode="auto")["id"]
    assert rules.evaluate_all() == {"checked": 0, "fired": 0}
    assert fake.mutations() == [] and not _events()
    assert _rule(rid).last_checked_at is None


def test_brief_rule_starts_flash(fake, monkeypatch):
    from bot.routines import flash

    got: list[str] = []
    done = threading.Event()
    monkeypatch.setattr(flash, "run", lambda trigger: (got.append(trigger), done.set()))
    with SessionLocal.begin() as s:
        s.add(MarketRegime(as_of=utcnow(), vix=40.0, regime_label="risk_off"))
    rid = rules.create("brief", "VIX spike", {"all": [{"metric": "vix", "op": ">", "value": 30}]},
                       cooldown_min=5)["id"]
    assert rules.evaluate_all()["fired"] == 1
    assert done.wait(5)
    assert "VIX spike" in got[0] and "40" in got[0]
    assert _events("brief", f"brief:{rid}")
    _age_fire(rid, 30)  # brief cooldown is at least 60 min
    assert rules.evaluate_all()["fired"] == 0
    # After the close the condition is still true and the cooldown is over,
    # but the session is: no second LLM brief until the next open. The alert
    # beside it is a plain event and still fires.
    _age_fire(rid, 600)
    fake.is_open = False
    aid = rules.create("alert", "VIX hot", {"all": [{"metric": "vix", "op": ">", "value": 30}]})["id"]
    assert rules.evaluate_all() == {"checked": 1, "fired": 1}
    assert _events("alert", f"alert:{aid}") and len(got) == 1
    fake.is_open = True
    wrapped: list[int] = []
    assert rules.evaluate_all(brief_wrap=lambda fn: (wrapped.append(1), fn()))["fired"] == 1
    for _ in range(50):
        if len(got) == 2:
            break
        threading.Event().wait(0.1)  # `done` is already set by the first brief
    assert len(got) == 2 and wrapped == [1]  # the scheduler's retry wrapper ran it


def test_test_fires_nothing_and_keeps_cross_state(fake):
    fake.quotes["NVDA"] = 100.0
    rid = rules.create("loop", "NVDA dip", PRICE_BELOW_120, BUY_NVDA, mode="auto")["id"]
    out = rules.test(rid)
    assert out["met"] is True and out["state"]["clauses"][0]["observed"] == 100.0
    assert out["describe"].startswith("When NVDA price < $120")
    assert fake.mutations() == [] and not _events()
    assert _rule(rid).last_state is None


def test_log_lists_fires_and_loop_refusals_only(fake, regime):
    fake.quotes["NVDA"] = 100.0
    rules.create("alert", "a", PRICE_BELOW_120)
    rules.create("loop", "l", PRICE_BELOW_120, BUY_NVDA, mode="auto")
    control.set_paused(True)
    rules.evaluate_all()
    with control.acting_as("midday"):
        from bot.llm import tools
        tools._h_log_decision({"symbol": "NVDA", "action": "hold", "reason": "not this one, a routine's"})
    kinds = sorted(e["kind"] for e in rules.log())
    assert kinds == ["alert", "checked"]


# --- Desk tools ----------------------------------------------------------------


def test_desk_tools_validate_before_the_card(fake):
    from bot.llm import chat_tools
    from bot.llm.chat_tools import ChatContext

    loop = chat_tools.get("create_loop")
    assert loop.write and chat_tools.get("test_rule") and not chat_tools.get("test_rule").write
    with pytest.raises(ToolError, match="unknown metric"):
        loop.describe({"name": "x", "condition": {"all": [{"metric": "RSI", "symbol": "NVDA",
                                                            "op": "<", "value": 30}]},
                       "action": BUY_NVDA, "source_text": "x"})
    args = {"name": "NVDA dip", "condition": '{"all":[{"metric":"price","symbol":"NVDA","op":"<","value":120}]}',
            "action": BUY_NVDA, "source_text": "buy NVDA under 120"}
    card = loop.describe(args)
    assert "When NVDA price < $120 → BUY $1,000 NVDA (APPROVE)" in card and "queues" in card
    assert "Cooldown 60 min between fires." in card
    alert = chat_tools.get("create_alert").describe({k: v for k, v in args.items() if k != "action"})
    assert "no repeats while it stays true" in alert and "Cooldown" not in alert
    ctx = ChatContext(emit=lambda e: None)
    out = loop.run(args, ctx)
    assert ctx.changed and out["kind"] == "loop" and out["mode"] == "approve"
    assert chat_tools.get("list_rules").run({}, ctx)["rules"][0]["id"] == out["id"]
    assert "Pause loop" in chat_tools.get("set_rule_status").describe({"rule_id": out["id"], "status": "paused"})


# --- API -----------------------------------------------------------------------


def test_api_smoke(fake):
    from api.main import app

    fake.quotes["NVDA"] = 100.0
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    r = c.post("/rules", json={"kind": "loop", "name": "NVDA dip", "condition": PRICE_BELOW_120,
                               "action": BUY_NVDA, "source_text": "buy NVDA under 120"})
    assert r.status_code == 200, r.text
    rule = r.json()
    assert rule["describe"] == "When NVDA price < $120 → BUY $1,000 NVDA (APPROVE)"
    assert rule["created_at"].endswith("+00:00") and rule["status"] == "active"
    assert c.get("/rules").json()["rules"][0]["id"] == rule["id"]
    t = c.post(f"/rules/{rule['id']}/test").json()
    assert t["met"] is True and fake.mutations() == []
    bad = c.post("/rules", json={"kind": "alert", "name": "x", "condition": {"all": [{"metric": "nope"}]}})
    assert bad.status_code == 400 and "unknown metric" in bad.json()["detail"]
    assert c.post(f"/rules/{rule['id']}/status", json={"status": "paused"}).json()["status"] == "paused"
    assert c.post("/rules/999/test").status_code == 404
    m = c.get("/rules/metrics").json()
    assert {"price", "vix"} <= {x["id"] for x in m["metrics"]} and "crosses_above" in m["ops"]
    assert c.get("/rules/log").json() == {"events": []}
