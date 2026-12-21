"""Standing rules: alerts (Bloomberg ALRT), Loops (Robinhood's standing
orders) and brief triggers (Bloomberg ASKB's "brief on a market trigger").

A rule is fixed JSON the user signed off on — a condition in the DSL below
plus, for a Loop, one order. The evaluator never re-reads ``source_text``;
what fires is exactly what ``describe`` showed on the card.

Condition DSL (spec §B): ``{"all": [clause...]}`` and/or ``{"any": [...]}``,
``clause = {metric, symbol?, op, value}``. Metric ids and their definitions
live in ``bot.metrics`` so a Loop and a screen that say ``rsi14 < 30`` mean
the same number. ``crosses_*`` compares against the value stored in
``Rule.last_state`` by the previous check.

Orders go through ``tools._h_place_buy/_h_place_sell`` inside
``control.acting_as("loop:<id>")`` — the handlers are the trust boundary
(caps, PAUSE, blackout, wash window, approval queue); nothing here relaxes
or pre-checks them.
"""
from __future__ import annotations

import math
import operator
import threading
from datetime import datetime, timedelta, timezone

from loguru import logger
from sqlalchemy import and_, desc, or_, select

from bot import control, events, metrics
from bot.config import LLM_MIN_THESIS_CHARS
from bot.db import AgentEvent, Rule, SessionLocal
from bot.llm import tools

KINDS = ("alert", "loop", "brief")
MODES = ("auto", "approve")
STATUSES = ("active", "paused", "done", "deleted")
OPS = ("<", "<=", ">", ">=", "==", "!=", "crosses_above", "crosses_below")
REGIMES = ("risk_on", "neutral", "risk_off")
BRIEF_MIN_COOLDOWN = 60
MAX_CLAUSES = 8

_CMP = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "==": operator.eq, "!=": operator.ne}
_OP_ALIASES = {"≤": "<=", "≥": ">=", "=": "==", "≠": "!=", "<>": "!="}
_OP_TEXT = {"<": "<", "<=": "≤", ">": ">", ">=": "≥", "==": "=", "!=": "≠",
            "crosses_above": "crosses above", "crosses_below": "crosses below"}
_SHORT = {
    "price": "price", "day_change_pct": "day change", "pnl_pct": "P/L vs cost",
    "from_peak_pct": "off peak", "weight_pct": "weight", "rsi14": "RSI(14)",
    "sma50_gap_pct": "vs 50-day avg", "sma200_gap_pct": "vs 200-day avg",
    "ret_20d_pct": "20-day return", "sentiment_24h": "24h news sentiment",
    "news_count_24h": "24h headlines", "politician_buys_7d": "politician buys (7d)",
    "earnings_in_days": "days to earnings", "vix": "VIX", "spy_day_change_pct": "SPY day change",
    "regime": "regime", "equity_day_change_pct": "account day change", "cash_pct": "cash",
}


class RuleError(ValueError):
    """Invalid rule. The message goes verbatim to the Desk model / the API
    caller, so it names the fix."""


class RuleNotFound(RuleError):
    pass


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _symbol(raw, where: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise RuleError(f"{where}: symbol is required (e.g. 'NVDA')")
    try:
        return tools._normalize_symbol(raw)
    except tools.ToolError as exc:
        raise RuleError(f"{where}: {exc}") from None


def _number(raw, where: str) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise RuleError(f"{where}: value must be a number, got {raw!r}") from None
    if isinstance(raw, bool) or not math.isfinite(v):
        raise RuleError(f"{where}: value must be a finite number, got {raw!r}")
    return v


def _clause(c, where: str) -> dict:
    if not isinstance(c, dict):
        raise RuleError(f"{where}: clause must be an object {{metric, symbol?, op, value}}")
    m = c.get("metric")
    if m not in metrics.SYMBOL_METRICS and m not in metrics.PORTFOLIO_METRICS:
        raise RuleError(
            f"{where}: unknown metric {m!r}. Symbol metrics: {', '.join(metrics.SYMBOL_METRICS)}. "
            f"Portfolio metrics: {', '.join(metrics.PORTFOLIO_METRICS)}."
        )
    op = _OP_ALIASES.get(str(c.get("op", "")).strip(), str(c.get("op", "")).strip())
    if op not in OPS:
        raise RuleError(f"{where}: op must be one of {', '.join(OPS)}; got {c.get('op')!r}")
    out: dict = {"metric": m, "op": op}
    if m in metrics.SYMBOL_METRICS:
        out["symbol"] = _symbol(c.get("symbol"), f"{where} ({m})")
    # A symbol on a portfolio metric (vix, regime…) is ignored, not an error.
    if m == "regime":
        v = str(c.get("value", "")).strip().lower()
        if op not in ("==", "!="):
            raise RuleError(f"{where}: regime compares with == or != only")
        if v not in REGIMES:
            raise RuleError(f"{where}: regime value must be one of {', '.join(REGIMES)}")
        out["value"] = v
    else:
        out["value"] = _number(c.get("value"), where)
    return out


def _norm_condition(cond) -> dict:
    # The local model sometimes sends a bare clause or a bare list: both mean "all".
    if isinstance(cond, list):
        cond = {"all": cond}
    elif isinstance(cond, dict) and "metric" in cond:
        cond = {"all": [cond]}
    if not isinstance(cond, dict):
        raise RuleError('condition must be {"all": [clause...]} and/or {"any": [clause...]}')
    extra = set(cond) - {"all", "any"}
    if extra:
        raise RuleError(f"condition keys must be 'all' and/or 'any'; got {sorted(extra)}")
    out = {}
    for key in ("all", "any"):
        if key in cond and cond[key]:
            if not isinstance(cond[key], list):
                raise RuleError(f"condition.{key} must be a list of clauses")
            out[key] = [_clause(c, f"{key}[{i}]") for i, c in enumerate(cond[key])]
    n = sum(len(v) for v in out.values())
    if n == 0:
        raise RuleError("condition needs at least one clause")
    if n > MAX_CLAUSES:
        raise RuleError(f"at most {MAX_CLAUSES} clauses per rule")
    return out


def _norm_action(kind: str, action) -> dict | None:
    if kind == "alert":
        if action:
            raise RuleError("an alert only notifies; it takes no action (use a loop to trade)")
        return None
    if kind == "brief":
        if action and action != {"brief": True}:
            raise RuleError('a brief rule\'s action is {"brief": true}')
        return {"brief": True}
    if not isinstance(action, dict):
        raise RuleError('a loop needs an action: {"side":"buy","symbol","notional_usd"} '
                        'or {"side":"sell","symbol","qty": number|"all"}')
    side = str(action.get("side", "")).lower()
    sym = _symbol(action.get("symbol"), "action")
    if side == "buy":
        n = _number(action.get("notional_usd"), "action.notional_usd")
        if n <= 0:
            raise RuleError("action.notional_usd must be > 0")
        out = {"side": "buy", "symbol": sym, "notional_usd": round(n, 2)}
        if action.get("thesis"):
            out["thesis"] = str(action["thesis"])[:2000]
        return out
    if side == "sell":
        q = action.get("qty", "all")
        if not (isinstance(q, str) and q.strip().lower() == "all"):
            q = _number(q, "action.qty")
            if q <= 0:
                raise RuleError('action.qty must be > 0 or "all"')
        else:
            q = "all"
        out = {"side": "sell", "symbol": sym, "qty": q}
        if action.get("reason"):
            out["reason"] = str(action["reason"])[:2000]
        return out
    raise RuleError(f"action.side must be buy or sell; got {action.get('side')!r}")


def validate(kind: str, condition, action=None, mode: str = "approve") -> tuple[dict, dict | None, str]:
    """Normalized ``(condition, action, mode)`` or ``RuleError``."""
    if kind not in KINDS:
        raise RuleError(f"kind must be one of {', '.join(KINDS)}")
    mode = (mode or "approve").lower()
    if mode not in MODES:
        raise RuleError(f"mode must be auto or approve; got {mode!r}")
    return _norm_condition(condition), _norm_action(kind, action), mode


# ---------------------------------------------------------------------------
# Plain English — what the user signs off on
# ---------------------------------------------------------------------------


def _f(r, key):
    return r.get(key) if isinstance(r, dict) else getattr(r, key, None)


def _unit(metric: str) -> str:
    spec = metrics.SYMBOL_METRICS.get(metric) or metrics.PORTFOLIO_METRICS.get(metric)
    return spec[1] if spec else ""


def _fmt(metric: str, v) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, str):
        return v
    unit = _unit(metric)
    if unit == "$":
        s = f"{v:,.2f}"
        return "$" + (s[:-3] if s.endswith(".00") else s)
    s = f"{round(float(v), 2):g}"
    return s + "%" if unit == "%" else s


def _action_text(act: dict) -> str:
    if act.get("side") == "buy":
        return f"BUY {_fmt('price', act['notional_usd'])} {act['symbol']}"
    q = act.get("qty", "all")
    return f"SELL {'all' if q == 'all' else f'{q:g} sh'} {act.get('symbol')}"


def _clauses(cond: dict | None) -> list[dict]:
    cond = cond or {}
    return list(cond.get("all") or []) + list(cond.get("any") or [])


def _join(clauses: list[dict], word: str) -> str:
    parts, prev = [], None
    for c in clauses:
        sym = c.get("symbol")
        subj = f"{sym} " if sym and sym != prev else ""
        prev = sym
        parts.append(f"{subj}{_SHORT.get(c['metric'], c['metric'])} {_OP_TEXT[c['op']]} "
                     f"{_fmt(c['metric'], c['value'])}")
    return f" {word} ".join(parts)


def describe(rule) -> str:
    """"When NVDA price ≤ $120 and RSI(14) < 30 → BUY $1,000 NVDA (APPROVE)"."""
    cond = _f(rule, "condition") or {}
    alls, anys = cond.get("all") or [], cond.get("any") or []
    when = _join(alls, "and")
    if anys:
        ors = _join(anys, "or")
        when = f"{when} and ({ors})" if alls and len(anys) > 1 else (f"{when} and {ors}" if alls else ors)
    kind, act = _f(rule, "kind"), _f(rule, "action") or {}
    tags = []
    if kind == "loop":
        then = _action_text(act)
        tags.append((_f(rule, "mode") or "approve").upper())
    else:
        then = "FLASH BRIEF" if kind == "brief" else "ALERT"
    if _f(rule, "once"):
        tags.append("once")
    return f"When {when} → {then}" + (f" ({', '.join(tags)})" if tags else "")


def _observed(state: dict) -> str:
    return " · ".join(
        f"{c.get('symbol') + ' ' if c.get('symbol') else ''}{_SHORT.get(c['metric'], c['metric'])} "
        f"{_fmt(c['metric'], c.get('observed'))}"
        for c in state.get("clauses", [])
    )


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def as_dict(r: Rule) -> dict:
    out = {}
    for col in Rule.__table__.columns:
        v = getattr(r, col.name)
        out[col.name] = _aware(v).isoformat() if isinstance(v, datetime) else v
    out["describe"] = describe(r)
    return out


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def normalize(kind: str, name: str, condition, action=None, mode: str = "approve", severity: int = 1,
              cooldown_min: int = 60, once: bool = False, source_text: str | None = None) -> dict:
    """Every field of a new rule, validated — what ``create`` stores and what
    a Desk card shows before the user signs off."""
    cond, act, mode = validate(kind, condition, action, mode)
    name = (name or "").strip()[:80]
    if not name:
        raise RuleError("name is required (a short label, e.g. 'NVDA dip buy')")
    try:
        severity, cooldown_min = int(severity), int(cooldown_min)
    except (TypeError, ValueError):
        raise RuleError("severity and cooldown_min must be integers") from None
    if not 0 <= severity <= 3:
        raise RuleError("severity must be 0-3")
    if not 1 <= cooldown_min <= 10080:
        raise RuleError("cooldown_min must be 1-10080 (a week)")
    if kind == "brief":
        # Each brief is a full research routine; one an hour is plenty.
        cooldown_min = max(cooldown_min, BRIEF_MIN_COOLDOWN)
    return {"kind": kind, "name": name, "condition": cond, "action": act, "mode": mode,
            "severity": severity, "cooldown_min": cooldown_min, "once": bool(once),
            "source_text": (str(source_text).strip()[:2000] or None) if source_text else None}


def create(kind: str, name: str, condition, action=None, mode: str = "approve", severity: int = 1,
           cooldown_min: int = 60, once: bool = False, source_text: str | None = None) -> dict:
    spec = normalize(kind, name, condition, action, mode, severity, cooldown_min, once, source_text)
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as s:
        r = Rule(created_at=now, updated_at=now, status="active", fire_count=0, **spec)
        s.add(r)
        s.flush()
        return as_dict(r)


def _load(rid: int) -> Rule:
    with SessionLocal() as s:
        r = s.get(Rule, int(rid))
    if r is None:
        raise RuleNotFound(f"rule {rid} not found")
    return r


def get(rid: int) -> dict:
    return as_dict(_load(rid))


def list_(status: str | None = None) -> list[dict]:
    """Newest first. No status = everything but deleted."""
    q = select(Rule).order_by(desc(Rule.id))
    q = q.where(Rule.status == status) if status else q.where(Rule.status != "deleted")
    with SessionLocal() as s:
        return [as_dict(r) for r in s.scalars(q).all()]


def set_status(rid: int, status: str) -> dict:
    if status not in ("active", "paused", "deleted"):
        raise RuleError("status must be active, paused or deleted")
    with SessionLocal.begin() as s:
        r = s.get(Rule, int(rid))
        if r is None:
            raise RuleNotFound(f"rule {rid} not found")
        r.status, r.updated_at = status, datetime.now(timezone.utc)
        s.flush()
        return as_dict(r)


def log(limit: int = 100) -> list[dict]:
    """Rule fires plus refused-Loop ``checked`` events, newest first."""
    q = (select(AgentEvent)
         .where(or_(AgentEvent.kind.in_(KINDS),
                    and_(AgentEvent.kind == "checked",
                         or_(AgentEvent.source.like("loop:%"), AgentEvent.source.like("alert:%")))))
         .order_by(desc(AgentEvent.id)).limit(max(1, min(int(limit), 500))))
    with SessionLocal() as s:
        return [events.as_dict(e) for e in s.scalars(q).all()]


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def snapshot(rules: list) -> dict:
    """Metrics for every symbol the rules mention: one batched quote call
    (DB closes if the broker is down), then ``bot.metrics`` once."""
    clauses = [c for r in rules for c in _clauses(_f(r, "condition"))]
    syms = sorted({c["symbol"] for c in clauses if c.get("symbol")})
    port = any(c["metric"] in metrics.PORTFOLIO_METRICS for c in clauses)
    want = syms + (["SPY"] if port and "SPY" not in syms
                   and any(c["metric"] == "spy_day_change_pct" for c in clauses) else [])
    live: dict = {}
    if want:
        try:
            live = tools._alpaca().latest_quotes(want) or {}
        except Exception as exc:
            logger.warning("rules: live quotes failed, using DB prices: {}", exc)
    return {"symbol": metrics.symbol_metrics(syms, live_prices=live) if syms else {},
            "portfolio": metrics.portfolio_metrics(live_prices=live) if port else {}}


def evaluate(rule, cache: dict) -> tuple[bool, dict]:
    """``(met, state)``. ``state.values`` keeps the last known value per
    clause key so the next check can detect a cross."""
    prev = dict(((_f(rule, "last_state") or {}).get("values")) or {})
    cond = _f(rule, "condition") or {}
    rows, values = [], {}
    for group in ("all", "any"):
        for c in cond.get(group) or []:
            sym = c.get("symbol")
            key = f"{sym}:{c['metric']}" if sym else c["metric"]
            src = cache["symbol"].get(sym, {}) if sym else cache["portfolio"]
            obs = src.get(c["metric"])
            if obs is None:
                ok = False
            elif c["op"] == "crosses_above":
                ok = prev.get(key) is not None and prev[key] <= c["value"] < obs
            elif c["op"] == "crosses_below":
                ok = prev.get(key) is not None and prev[key] >= c["value"] > obs
            else:
                try:
                    ok = bool(_CMP[c["op"]](obs, c["value"]))
                except TypeError:  # a string metric against a number, or vice versa
                    ok = False
            if obs is not None:
                values[key] = obs
            rows.append({**c, "group": group, "observed": obs, "ok": ok})
    alls = [x["ok"] for x in rows if x["group"] == "all"]
    anys = [x["ok"] for x in rows if x["group"] == "any"]
    met = bool(rows) and all(alls) and (any(anys) if anys else True)
    state = {"at": datetime.now(timezone.utc).isoformat(), "met": met,
             "values": {**prev, **values}, "clauses": rows}
    return met, state


def test(rid: int) -> dict:
    """Evaluate now and fire nothing. ``last_state`` is not written, so a
    test never consumes a pending cross."""
    r = _load(rid)
    met, state = evaluate(r, snapshot([r]))
    return {"met": met, "state": state, "describe": describe(r)}


def _thesis(r: Rule, state: dict, given: str | None) -> str:
    """A Loop order's thesis/reason: the rule itself, so the trade log and
    the holdings dossier say exactly why it traded."""
    created = _aware(r.created_at)
    text = (f"Standing Loop #{r.id} \"{r.name}\" signed off by the user on "
            f"{created:%Y-%m-%d}: {describe(r)}. Condition met: {_observed(state)}.")
    if r.source_text:
        text += f" The user's words: \"{r.source_text[:300]}\"."
    if given and given.strip():
        text = f"{given.strip()} — {text}"
    if len(text.strip()) < LLM_MIN_THESIS_CHARS:
        text += " Placed by the Loop evaluator; every bot cap re-checked by the order handler."
    return text


def _fire_loop(r: Rule, state: dict, src: str) -> tuple[bool, dict]:
    """Returns ``(fired, extra_state)``. A cap refusal is not a fire: the
    rule stays armed and retries each check, but logs the refusal at most
    once per cooldown."""
    act = dict(r.action or {})
    sym, buy = act["symbol"], act["side"] == "buy"
    handler = tools._h_place_buy if buy else tools._h_place_sell
    args = {"symbol": sym, "notional_usd": act["notional_usd"]} if buy else \
        {"symbol": sym, "qty": act.get("qty", "all")}
    why = "thesis" if buy else "reason"
    given = act.get(why)
    args[why] = given if len((given or "").strip()) >= LLM_MIN_THESIS_CHARS else _thesis(r, state, given)
    try:
        with control.acting_as(src, queue=(r.mode == "approve")):
            res = handler(args)
    except tools.ToolError as err:
        now = datetime.now(timezone.utc)
        last = (r.last_state or {}).get("refused_at")
        quiet = last and datetime.fromisoformat(last) + timedelta(minutes=r.cooldown_min) > now
        if not quiet:
            events.record("checked", src, f"{sym}: Loop condition met, order refused", symbol=sym,
                          detail=str(err), severity=1, ref=r.id,
                          payload={"rule_id": r.id, "describe": describe(r)})
            last = now.isoformat()
        return False, {"refused_at": last, "refusal": str(err)[:500]}
    outcome = "queued for your approval" if res.get("status") == "queued" else res.get("status", "placed")
    events.record(
        "loop", src, f"Loop \"{r.name}\": {_action_text(act)} {outcome}",
        symbol=sym, detail=f"{describe(r)}\nObserved: {_observed(state)}",
        severity=r.severity, ref=r.id,
        payload={"rule_id": r.id, "result": res, "values": state["values"]},
    )
    return True, {}


def _run_brief(trigger: str, wrap=None) -> None:
    from bot.routines import flash  # lazy: pulls in the LLM runner
    try:
        (wrap or (lambda fn: fn()))(lambda: flash.run(trigger))
    except Exception:
        logger.exception("flash brief failed")


def _may_hold(clauses: list[dict]) -> bool:
    """Could the condition be true, with every metric that has no data given
    the benefit of the doubt? A data outage is not a cleared condition, but
    one clause known to be false is."""
    ok = {g: [c["ok"] or c["observed"] is None for c in clauses if c["group"] == g] for g in ("all", "any")}
    return all(ok["all"]) and (any(ok["any"]) if ok["any"] else True)


def _process(r: Rule, cache: dict, now: datetime, brief_wrap=None) -> bool:
    met, state = evaluate(r, cache)
    prior = r.last_state or {}
    for k in ("refused_at", "refusal"):  # carry the refusal throttle forward
        if k in prior:
            state[k] = prior[k]
    # An alert announces a condition once and re-arms when it clears. "Regime
    # is risk_off" stays true for weeks: on cooldown alone it paged at
    # severity 3 every day (14 times from Dec 1 to Dec 18, 2026).
    last = _aware(r.last_fired_at)
    announced = r.kind == "alert" and bool(prior.get("announced")) and _may_hold(state["clauses"])
    if announced and any(c["metric"].endswith("day_change_pct") for c in state["clauses"]):
        # "Down 2% today" is a new condition each day. The PC can sleep from
        # one session into the next, so no check may ever see it clear.
        announced = last is not None and metrics.today_ny(last) == metrics.today_ny(now)
    cooldown = max(r.cooldown_min, BRIEF_MIN_COOLDOWN if r.kind == "brief" else 1)
    fired = False
    if met and not announced and (last is None or last + timedelta(minutes=cooldown) <= now):
        src = f"{r.kind}:{r.id}"
        if r.kind == "alert":
            events.record("alert", src, f"Alert: {r.name}",
                          symbol=next((c["symbol"] for c in _clauses(r.condition) if c.get("symbol")), None),
                          detail=f"{describe(r)}\nObserved: {_observed(state)}", severity=r.severity,
                          ref=r.id, payload={"rule_id": r.id, "values": state["values"]})
            fired = True
        elif r.kind == "brief":
            trigger = f"rule #{r.id} \"{r.name}\": {describe(r)}. Observed: {_observed(state)}"
            threading.Thread(target=_run_brief, args=(trigger, brief_wrap), daemon=True,
                             name=f"brief-rule-{r.id}").start()
            events.record("brief", src, f"Flash brief started: {r.name}", detail=trigger,
                          severity=r.severity, ref=r.id, payload={"rule_id": r.id})
            fired = True
        else:
            fired, extra = _fire_loop(r, state, src)
            state.update(extra)
            if fired:
                state.pop("refused_at", None)
                state.pop("refusal", None)
    if r.kind == "alert":
        state["announced"] = announced or fired
    with SessionLocal.begin() as s:  # after the broker call, never across it
        row = s.get(Rule, r.id)
        if row is not None:
            row.last_checked_at, row.last_state = now, state
            if fired:
                row.fire_count = (row.fire_count or 0) + 1
                row.last_fired_at = now
                if row.once:
                    row.status = "done"
    return fired


def evaluate_all(brief_wrap=None) -> dict:
    """Every 5 min from ``bot.main._agent_tick``. No active rules → no
    broker call at all. Loops are only evaluated while the market is open,
    so a ``crosses_*`` Loop compares the last regular-hours value with the
    next one instead of losing an overnight cross to a closed market.

    Briefs wait for the open too: "account down 1.5% today" stays true all
    evening, so on 2026-11-19/20 it re-ran the same LLM brief at 20:05, 18:20
    and 22:25 ET (4 of its 8 fires) on a session that was over. ``brief_wrap``
    runs a fired brief — the scheduler passes its retry-on-fallback wrapper."""
    with SessionLocal() as s:
        rules = list(s.scalars(select(Rule).where(Rule.status == "active").order_by(Rule.id)).all())
    if not rules:
        return {"checked": 0, "fired": 0}
    if any(r.kind in ("loop", "brief") for r in rules):
        try:
            market_open = bool(tools._alpaca().market_is_open())
        except Exception as exc:
            logger.warning("rules: market clock failed, skipping Loops and briefs: {}", exc)
            market_open = False
        if not market_open:
            rules = [r for r in rules if r.kind not in ("loop", "brief")]
    if not rules:
        return {"checked": 0, "fired": 0}
    cache = snapshot(rules)
    now = datetime.now(timezone.utc)
    fired = 0
    for r in rules:
        try:
            fired += _process(r, cache, now, brief_wrap)
        except Exception:
            logger.exception("rule {} ({}) evaluation failed", r.id, r.kind)
    return {"checked": len(rules), "fired": fired}
