"""Desk tools for the agent control plane: activity feed, the proposal
queue (approve / decline), PAUSE, per-routine approval mode, and what-if
reviews. Writes are confirm-gated like every other Desk write."""
from __future__ import annotations

from bot import control, events, proposals
from bot.llm import tools as base
from bot.llm.chat_tools import ChatContext, ChatTool, ToolError

_WHATIF_THESIS = (
    "Desk what-if review requested by the user: a dry run through every cap and guard; "
    "no order is placed and nothing is recorded for it."
)


def _h_activity(args: dict, ctx: ChatContext) -> dict:
    kinds = args.get("kinds") or None
    try:
        limit = max(1, min(int(args.get("limit", 30)), 100))
    except (TypeError, ValueError):
        raise ToolError("limit must be an integer")
    return {"events": events.recent(limit=limit, kinds=kinds, symbol=args.get("symbol") or None),
            "control": control.state()}


def _h_proposals(args: dict, ctx: ChatContext) -> dict:
    status = args.get("status") or "pending"
    return {"proposals": proposals.list_(None if status == "all" else status, limit=30),
            "control": control.state()}


def _pid(args: dict) -> int:
    try:
        return int(args.get("proposal_id"))
    except (TypeError, ValueError):
        raise ToolError("proposal_id must be an integer")


def _describe_proposal(verb: str, args: dict) -> str:
    p = proposals.get(_pid(args))
    if p is None:
        raise ToolError(f"proposal {args.get('proposal_id')} not found")
    if p["status"] != "pending":
        raise ToolError(f"proposal {p['id']} is already {p['status']}")
    r = p["review"] or {}
    a = p["args"]
    size = f"${float(a['notional_usd']):,.2f}" if a.get("notional_usd") else f"{a.get('qty', 'all')} sh"
    lines = [f"{verb} proposal #{p['id']} from {p['source']}: {p['side'].upper()} {p['symbol']} {size}"]
    if p["side"] == "buy" and r:
        lines.append(f"Post-trade: position {r.get('post_position_pct', 0):.1%}, cash {r.get('post_cash_reserve_pct', 0):.1%}, "
                     f"sector {r.get('post_sector_exposure_pct', 0):.1%}")
        lines.append(f"Stop ${r.get('stop_price')} ({r.get('trail_pct', 0):.0%}) → {r.get('pnl_at_stop')}; "
                     f"cut ${r.get('cut_price')} → {r.get('pnl_at_cut')}; +10% → +{r.get('pnl_at_plus10')}")
    elif r:
        lines.append(f"Est. proceeds ${r.get('est_proceeds')}, P/L {r.get('pnl_usd')} vs cost")
    if verb == "Approve":
        lines.append("Every cap re-runs against a fresh snapshot before the order is sent.")
    if p.get("thesis"):
        lines.append(f"Thesis: {p['thesis'][:240]}")
    return "\n".join(lines)


def _r_approve(args: dict, ctx: ChatContext) -> dict:
    try:
        out = proposals.approve(_pid(args), by="desk")
    except proposals.ProposalError as exc:
        raise ToolError(str(exc))
    ctx.changed = True
    return out


def _r_decline(args: dict, ctx: ChatContext) -> dict:
    try:
        out = proposals.decline(_pid(args), by="desk", reason=str(args.get("reason") or ""))
    except proposals.ProposalError as exc:
        raise ToolError(str(exc))
    ctx.changed = True
    return out


def _d_pause(args: dict) -> str:
    on = bool(args.get("paused"))
    if on:
        return ("PAUSE the agent: routines and Loops stop placing, cancelling or re-stopping orders "
                "until you resume. Your own Desk/ticket trades, approvals and the 5-min protective "
                "synthetic stops keep working.")
    return "Resume the agent: routines and AUTO Loops may place orders again (within every cap)."


def _r_pause(args: dict, ctx: ChatContext) -> dict:
    ctx.changed = True
    return control.set_paused(bool(args.get("paused")), by="desk", reason=str(args.get("reason") or ""))


def _d_mode(args: dict) -> str:
    routine, mode = args.get("routine"), args.get("mode")
    if routine not in control.QUEUEABLE_ROUTINES or mode not in control.MODES:
        raise ToolError(f"routine must be one of {control.QUEUEABLE_ROUTINES}, mode one of {control.MODES}")
    if mode == "approve":
        return f"Switch {routine} to APPROVE: its orders wait in the queue for your tap and expire at the close."
    return f"Switch {routine} to AUTO: its orders submit immediately within every cap."


def _r_mode(args: dict, ctx: ChatContext) -> dict:
    ctx.changed = True
    return control.set_approval_mode(str(args["routine"]), str(args["mode"]), by="desk")


def _h_review(args: dict, ctx: ChatContext) -> dict:
    side = str(args.get("side") or "buy").lower()
    sym = args.get("symbol")
    if not sym:
        raise ToolError("symbol is required")
    if side == "buy":
        if not args.get("notional_usd"):
            raise ToolError("notional_usd is required for a buy review")
        return base._h_review_buy({"symbol": sym, "notional_usd": args["notional_usd"],
                                   "thesis": args.get("thesis") or _WHATIF_THESIS})
    if side == "sell":
        return base._h_review_sell({"symbol": sym, "qty": args.get("qty", "all"),
                                    "reason": args.get("reason") or _WHATIF_THESIS})
    raise ToolError("side must be buy or sell")


def tools() -> list[ChatTool]:
    pid = {"type": "object", "properties": {"proposal_id": {"type": "integer"},
                                            "reason": {"type": "string"}}, "required": ["proposal_id"]}
    return [
        ChatTool(
            "get_agent_activity",
            "The agent activity ledger, newest first: orders, proposals, approvals, 'checked, no order' "
            "decisions, alert and Loop fires, PAUSE, routine starts/ends. Plus PAUSE + approval modes.",
            {"type": "object", "properties": {
                "limit": {"type": "integer"}, "symbol": {"type": "string"},
                "kinds": {"type": "array", "items": {"type": "string"}}}},
            _h_activity, lambda a: "Reading agent activity",
        ),
        ChatTool(
            "list_proposals",
            "Orders waiting for the user's approval (routines in APPROVE mode, APPROVE Loops, MCP), with "
            "their what-if review. status: pending (default) | executed | declined | expired | failed | all.",
            {"type": "object", "properties": {"status": {"type": "string"}}},
            _h_proposals, lambda a: "Checking the approval queue",
        ),
        ChatTool(
            "approve_proposal", "Approve a queued order; every cap re-runs before it is sent.",
            pid, _r_approve, lambda a: f"Approve #{a.get('proposal_id')}",
            write=True, describe=lambda a: _describe_proposal("Approve", a),
        ),
        ChatTool(
            "decline_proposal", "Decline a queued order (optional reason).",
            pid, _r_decline, lambda a: f"Decline #{a.get('proposal_id')}",
            write=True, describe=lambda a: _describe_proposal("Decline", a),
        ),
        ChatTool(
            "set_agent_pause",
            "The kill switch. paused=true stops routines and Loops from placing/cancelling orders; "
            "paused=false resumes.",
            {"type": "object", "properties": {"paused": {"type": "boolean"}, "reason": {"type": "string"}},
             "required": ["paused"]},
            _r_pause, lambda a: "PAUSE agent" if a.get("paused") else "Resume agent",
            write=True, describe=_d_pause,
        ),
        ChatTool(
            "set_approval_mode",
            "Per-routine approval mode for the order windows: execute or midday → auto (submit within caps) "
            "or approve (queue for the user's tap).",
            {"type": "object", "properties": {
                "routine": {"type": "string", "enum": list(control.QUEUEABLE_ROUTINES)},
                "mode": {"type": "string", "enum": list(control.MODES)}}, "required": ["routine", "mode"]},
            _r_mode, lambda a: f"{a.get('routine')} → {str(a.get('mode', '')).upper()}",
            write=True, describe=_d_mode,
        ),
        ChatTool(
            "review_trade",
            "What-if: run a buy (symbol + notional_usd) or sell (symbol + qty|'all') through every bot cap "
            "WITHOUT placing it. Returns post-trade position/cash/sector %, stop and cut prices, P/L at each, "
            "or the rule that blocks it. Use before proposing any trade.",
            {"type": "object", "properties": {
                "side": {"type": "string", "enum": ["buy", "sell"]}, "symbol": {"type": "string"},
                "notional_usd": {"type": "number"}, "qty": {}}, "required": ["side", "symbol"]},
            _h_review, lambda a: f"What-if {str(a.get('side', '')).upper()} {a.get('symbol')}",
        ),
    ]
