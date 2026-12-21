"""Desk tools for alerts, Loops and brief triggers. The local model compiles
the user's words into the condition DSL from these descriptions alone, so
the DSL is documented here compactly. ``describe`` validates first: a bad
metric or op comes back as a ToolError the model fixes before the user ever
sees a card, and the card shows the compiled rule in plain English — the
fixed rule is what the user signs off on, never the model's paraphrase."""
from __future__ import annotations

import json

from bot import metrics, rules
from bot.llm.chat_tools import ChatContext, ChatTool, ToolError


def _metric_list(spec: dict) -> str:
    return ", ".join(f"{k}{f' [{u}]' if u else ''}" for k, (_, u, _) in spec.items())


_DSL = (
    'condition = {"all":[clause,...]} (every clause true) and/or {"any":[clause,...]} (at least one). '
    'clause = {"metric": id, "symbol": "NVDA" (symbol metrics only), "op": one of '
    '< <= > >= == != crosses_above crosses_below, "value": number}. '
    f"Symbol metrics: {_metric_list(metrics.SYMBOL_METRICS)}. "
    "pnl_pct, from_peak_pct (≤0) and weight_pct exist only for held names. "
    f"Portfolio metrics (no symbol): {_metric_list(metrics.PORTFOLIO_METRICS)}; "
    "regime takes value risk_on|neutral|risk_off with == or !=. "
    "Every [%] metric is in PERCENT POINTS: 'down 5%' = -5 (never -0.05). "
    "crosses_above/below fire only when the value moves through the level between two 5-min checks; "
    "plain < > on an alert fire once, then again only after the condition has cleared (a "
    "day_change_pct one also re-arms each day); on a Loop or brief they fire whenever true, "
    "then wait cooldown_min. "
    "source_text = the user's own words, verbatim."
)


def _obj(args: dict, key: str):
    """The local model sometimes sends a JSON object as a string."""
    v = args.get(key)
    if isinstance(v, str) and v.strip()[:1] in "{[":
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            raise ToolError(f"{key} is not valid JSON")
    return v


def _validated(kind: str, args: dict) -> dict:
    try:
        return rules.normalize(
            kind, str(args.get("name") or ""), _obj(args, "condition"),
            _obj(args, "action") if kind == "loop" else None,
            str(args.get("mode") or "approve"), args.get("severity", 1),
            args.get("cooldown_min", 60), bool(args.get("once", False)), args.get("source_text"),
        )
    except rules.RuleError as exc:
        raise ToolError(str(exc))


def _describe(kind: str):
    def run(args: dict) -> str:
        s = _validated(kind, args)
        lines = [f"New {kind.upper()} “{s['name']}”", rules.describe(s)]
        if kind == "loop":
            lines.append(
                "APPROVE: each fire queues the order for your tap (expires at the close)."
                if s["mode"] == "approve" else
                "AUTO: each fire submits the order immediately, within every bot cap.")
            lines.append("Orders only in regular hours; PAUSE and every cap still apply.")
        elif kind == "brief":
            lines.append("Fires a research-only flash brief (never trades).")
        if s["once"]:
            lines.append("Fires once, then done.")
        elif kind == "alert":
            lines.append(f"Fires once each time it becomes true, at most every {s['cooldown_min']} min; "
                         "no repeats while it stays true.")
        else:
            lines.append(f"Cooldown {s['cooldown_min']} min between fires.")
        if s["source_text"]:
            lines.append(f"Your words: “{str(s['source_text'])[:200]}”")
        return "\n".join(lines)
    return run


def _create(kind: str):
    def run(args: dict, ctx: ChatContext) -> dict:
        out = rules.create(**_validated(kind, args))
        ctx.changed = True
        return out
    return run


def _rid(args: dict) -> int:
    try:
        return int(args.get("rule_id"))
    except (TypeError, ValueError):
        raise ToolError("rule_id must be an integer")


def _h_list(args: dict, ctx: ChatContext) -> dict:
    return {"rules": rules.list_(args.get("status") or None)}


def _d_status(args: dict) -> str:
    st = args.get("status")
    if st not in ("active", "paused", "deleted"):
        raise ToolError("status must be active, paused or deleted")
    try:
        r = rules.get(_rid(args))
    except rules.RuleError as exc:
        raise ToolError(str(exc))
    verb = {"active": "Activate", "paused": "Pause", "deleted": "Delete"}[st]
    return f"{verb} {r['kind']} #{r['id']} “{r['name']}” (now {r['status']})\n{r['describe']}"


def _r_status(args: dict, ctx: ChatContext) -> dict:
    try:
        out = rules.set_status(_rid(args), str(args.get("status")))
    except rules.RuleError as exc:
        raise ToolError(str(exc))
    ctx.changed = True
    return out


def _h_test(args: dict, ctx: ChatContext) -> dict:
    try:
        return rules.test(_rid(args))
    except rules.RuleError as exc:
        raise ToolError(str(exc))


def tools() -> list[ChatTool]:
    common = {
        "name": {"type": "string", "description": "short label, ≤80 chars"},
        "condition": {"type": "object", "description": "DSL — see create_alert"},
        "cooldown_min": {"type": "integer", "description": "minutes between fires, default 60"},
        "once": {"type": "boolean", "description": "fire once then stop"},
        "source_text": {"type": "string", "description": "the user's request, verbatim"},
    }
    req = ["name", "condition", "source_text"]
    return [
        ChatTool(
            "create_alert",
            "Standing alert: notify the user (activity feed + browser notification) when a condition holds. "
            "Never trades. " + _DSL + ' Example: "ping me if NVDA drops below 120 with RSI under 30" → '
            'condition {"all":[{"metric":"price","symbol":"NVDA","op":"<","value":120},'
            '{"metric":"rsi14","symbol":"NVDA","op":"<","value":30}]}. severity 0 info … 3 urgent.',
            {"type": "object", "properties": {**common, "severity": {"type": "integer"}}, "required": req},
            _create("alert"), lambda a: f"Alert: {a.get('name')}",
            write=True, describe=_describe("alert"),
        ),
        ChatTool(
            "create_loop",
            "Loop = a standing order: when the condition (create_alert's DSL) holds during regular hours, "
            "place ONE order. action buy: {\"side\":\"buy\",\"symbol\",\"notional_usd\": dollars}; "
            "sell: {\"side\":\"sell\",\"symbol\",\"qty\": shares or \"all\"}. mode \"approve\" (default; "
            "each fire queues for the user's tap) or \"auto\" (submits within every bot cap) — ask the user. "
            'Example: "buy $1000 NVDA if it falls 5% today and RSI is under 30" → condition '
            '{"all":[{"metric":"day_change_pct","symbol":"NVDA","op":"<=","value":-5},'
            '{"metric":"rsi14","symbol":"NVDA","op":"<","value":30}]}, action '
            '{"side":"buy","symbol":"NVDA","notional_usd":1000}. Stop-loss style: '
            '{"metric":"pnl_pct","symbol":"AAPL","op":"<=","value":-8} + sell all.',
            {"type": "object", "properties": {
                **common, "action": {"type": "object"},
                "mode": {"type": "string", "enum": ["approve", "auto"]}},
             "required": req + ["action"]},
            _create("loop"), lambda a: f"Loop: {a.get('name')}",
            write=True, describe=_describe("loop"),
        ),
        ChatTool(
            "create_brief_trigger",
            "Brief trigger: when the condition (create_alert's DSL) holds, run a research-only flash brief "
            "(news + signals write-up; never trades). Cooldown is at least 60 min. Example: \"brief me if "
            'the S&P drops 2% in a day" → {"all":[{"metric":"spy_day_change_pct","op":"<=","value":-2}]}.',
            {"type": "object", "properties": common, "required": req},
            _create("brief"), lambda a: f"Brief trigger: {a.get('name')}",
            write=True, describe=_describe("brief"),
        ),
        ChatTool(
            "list_rules",
            "The user's alerts, Loops and brief triggers with plain-English describe, status, fire_count, "
            "last_fired_at and last_state (observed values at the last check). status filter: "
            "active|paused|done|deleted; default all but deleted.",
            {"type": "object", "properties": {"status": {"type": "string"}}},
            _h_list, lambda a: "Reading standing rules",
        ),
        ChatTool(
            "set_rule_status",
            "Activate, pause or delete a rule by id (from list_rules).",
            {"type": "object", "properties": {
                "rule_id": {"type": "integer"},
                "status": {"type": "string", "enum": ["active", "paused", "deleted"]}},
             "required": ["rule_id", "status"]},
            _r_status, lambda a: f"Rule #{a.get('rule_id')} → {a.get('status')}",
            write=True, describe=_d_status,
        ),
        ChatTool(
            "test_rule",
            "Evaluate a rule right now against live data without firing it: met + each clause's observed value.",
            {"type": "object", "properties": {"rule_id": {"type": "integer"}}, "required": ["rule_id"]},
            _h_test, lambda a: f"Testing rule #{a.get('rule_id')}",
        ),
    ]
