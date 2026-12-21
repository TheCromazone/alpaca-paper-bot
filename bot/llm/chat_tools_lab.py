"""Desk tools for the research lab: replay a routine run, backtest a
strategy, read the virtual sleeves. All read-only. Results are trimmed for
the local model's context; the /lab page shows the full payloads."""
from __future__ import annotations

from bot import lab
from bot.llm.chat_tools import ChatContext, ChatTool, ToolError
from bot.llm.tools import ALL_ROUTINES


def _clip(v, n: int = 400):
    if isinstance(v, str) and len(v) > n:
        return v[: n - 1] + "…"
    if isinstance(v, dict):
        return {k: _clip(x, n) for k, x in v.items()}
    if isinstance(v, list):
        return [_clip(x, n) for x in v[:20]]
    return v


def _thin(points: list[dict], n: int = 24) -> list[dict]:
    """Every k-th point plus the last — enough shape to talk about."""
    if len(points) <= n:
        return points
    k = -(-len(points) // n)
    return points[::k] + ([points[-1]] if (len(points) - 1) % k else [])


def _h_replay(args: dict, ctx: ChatContext) -> dict:
    rid = args.get("run_id")
    if rid in (None, "", "latest"):
        routine = args.get("routine") or None
        if routine and routine not in ALL_ROUTINES:
            raise ToolError(f"routine must be one of {ALL_ROUTINES}")
        rid = lab.latest_run_id(routine)
        if rid is None:
            raise ToolError(f"no {routine or 'routine'} runs recorded yet")
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        raise ToolError("run_id must be an integer (or omit it and pass routine for the latest run)")
    out = lab.replay(rid)
    if out is None:
        raise ToolError(f"run {rid} not found")
    out["run"]["summary"] = _clip(out["run"]["summary"], 1200)
    out["steps"] = [_clip(s) for s in out["steps"][:60]]
    return out


def _h_backtest(args: dict, ctx: ChatContext) -> dict:
    try:
        out = lab.backtest(args.get("strategy"), start=args.get("start"), end=args.get("end"),
                           symbols=args.get("symbols"), capital=args.get("capital") or 100_000.0)
    except lab.LabError as exc:
        raise ToolError(str(exc))
    trades = out.pop("trades")
    curve = out.pop("equity_curve")
    return {**out, "trade_count": len(trades), "trades_tail": trades[-15:], "equity_curve_digest": _thin(curve)}


def _h_sleeves(args: dict, ctx: ChatContext) -> dict:
    return {"sleeves": [{**s, "curve": _thin(s["curve"], 12)} for s in lab.sleeves()]}


def tools() -> list[ChatTool]:
    return [
        ChatTool(
            "replay_run",
            "Replay one LLM routine run step by step (thinkBack): every tool call with args and result, the "
            "model's text, the trades it placed or proposed, the book before it ran, and how each traded "
            "symbol has moved since (price then vs latest close). Pass run_id, or routine for its latest run "
            "(neither = the latest run of any routine).",
            {"type": "object", "properties": {
                "run_id": {"type": "integer"},
                "routine": {"type": "string", "enum": list(ALL_ROUTINES)}}},
            _h_replay,
            lambda a: f"Replaying run #{a['run_id']}" if a.get("run_id") else f"Replaying latest {a.get('routine') or 'run'}",
        ),
        ChatTool(
            "run_backtest",
            "Backtest a strategy on the local daily bars (no lookahead: decide on day t's close, fill at day "
            "t+1's open, 0.05% slippage a side, equal-weight, max 10 positions; benchmark SPY; ≤3 years, "
            "≤60 symbols). strategy is an object with type plus params:\n"
            "- {type:'buy_hold'}\n"
            "- {type:'sma_cross', fast:20, slow:50} — long while the fast SMA is above the slow one\n"
            "- {type:'rsi_reversion', buy_below:30, sell_above:70} — buy oversold RSI(14), sell overbought\n"
            "- {type:'politician_follow', hold_days:30, min_amount:15000} — buy the session after a "
            "politician buy is disclosed, hold N days\n"
            "- {type:'rule', condition:{all:[{metric, op, value, symbol?}], any:[...]}} — long while the "
            "condition holds; metrics price, ret_20d_pct, rsi14, sma50_gap_pct, sma200_gap_pct, "
            "politician_buys_7d; ops < <= > >=; a clause with symbol (e.g. SPY) reads that symbol instead.\n"
            "start/end are YYYY-MM-DD (default: the last year). symbols defaults to the bot's universe. "
            "Returns stats (total_return_pct, cagr_pct, max_drawdown_pct, sharpe, win_rate 0-1, trades, "
            "expectancy_pct, spy_return_pct), the last trades and a thinned equity curve.",
            {"type": "object", "properties": {
                "strategy": {"type": "object", "properties": {
                    "type": {"type": "string", "enum": list(lab.STRATEGY_TYPES)}}, "required": ["type"]},
                "start": {"type": "string"}, "end": {"type": "string"},
                "symbols": {"type": "array", "items": {"type": "string"}, "maxItems": lab.MAX_SYMBOLS},
                "capital": {"type": "number"}},
                "required": ["strategy"]},
            _h_backtest,
            lambda a: f"Backtesting {(a.get('strategy') or {}).get('type', 'strategy') if isinstance(a.get('strategy'), dict) else a.get('strategy')}",
        ),
        ChatTool(
            "get_sleeves",
            "Virtual sub-accounts by who placed the order (llm routines, loop, desk, user, mcp, synthetic "
            "stop, quant): trades, buys, sells, realized P/L (FIFO; a sale's P/L goes to the sleeve that "
            "bought the lot), unrealized P/L of open lots, and a thinned value curve.",
            {"type": "object", "properties": {}},
            _h_sleeves, lambda a: "Reading the sleeves",
        ),
    ]
