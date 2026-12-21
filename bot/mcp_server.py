"""CROMAZ as an MCP server: ``python -m bot.mcp_server`` (stdio).

Robinhood, TradingView and IBKR expose accounts to AI clients over MCP; this
does the same for the paper bot under one hard rule: a client can read what
the Desk can read and can PROPOSE a trade, never place one. ``propose_trade``
parks the order in the proposal queue (source ``mcp``) through the same
``tools.py`` handler the routines use, so every cap runs at queue time and
again when the user approves it on the dashboard.

Hand-rolled JSON-RPC 2.0 over newline-delimited stdio (no ``mcp`` package):
initialize, notifications/initialized, ping, tools/list, tools/call. stdout
carries protocol frames only; logs go to stderr. Same DB and .env as the bot.
Setup: docs/mcp.md.
"""
from __future__ import annotations

import json
import sys
from typing import Any

from loguru import logger

from bot import control, proposals
from bot.config import LLM_MIN_THESIS_CHARS
from bot.llm import tools as base
from bot.llm.chat_tools import REGISTRY, ChatContext, ToolError

SERVER_INFO = {"name": "cromaz", "version": "1.0.0"}
DEFAULT_PROTOCOL = "2025-06-18"
# Drawer-only UI tools: they render a chart / navigate the dashboard.
_UI_ONLY = {"show_chart", "open_page"}

INSTRUCTIONS = (
    "CROMAZ is a personal Alpaca PAPER-trading bot. Read tools cover the book, trades, routine runs, "
    "news, signals, regime, earnings, memory files, replays, backtests and sleeves. review_trade runs "
    "a hypothetical order through every cap without placing it. propose_trade only QUEUES an order "
    "for the user's approval on the CROMAZ dashboard; it never executes, and unapproved proposals "
    "expire at the 16:00 ET close."
)

PROPOSE_TRADE = {
    "name": "propose_trade",
    "description": (
        "Queue a trade proposal for the user's approval (never executes). buy: symbol + notional_usd + "
        f"thesis (>= {LLM_MIN_THESIS_CHARS} chars: catalyst, why mispriced, variant view, datable "
        "catalyst, key risk). sell: symbol + qty (shares or 'all') + thesis (the exit reason). Every bot "
        "cap runs now (a refusal comes back as an error) and again at approval. Regular session only; "
        "refused while the agent is PAUSED. Run review_trade first to see the numbers."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "symbol": {"type": "string"},
            "notional_usd": {"type": "number", "exclusiveMinimum": 0},
            "qty": {"description": "sell size: shares, or 'all'", "anyOf": [{"type": "number"}, {"type": "string", "enum": ["all"]}]},
            "thesis": {"type": "string", "minLength": LLM_MIN_THESIS_CHARS},
        },
        "required": ["side", "symbol", "thesis"],
    },
}


def _propose_trade(args: dict) -> dict:
    side = str(args.get("side") or "").lower()
    symbol, thesis = args.get("symbol"), args.get("thesis")
    if side == "buy":
        if args.get("notional_usd") in (None, ""):
            raise ToolError("a buy proposal needs notional_usd")
        handler, call = base._h_place_buy, {"symbol": symbol, "notional_usd": args["notional_usd"], "thesis": thesis}
    elif side == "sell":
        if args.get("notional_usd") not in (None, "") and args.get("qty") in (None, ""):
            raise ToolError("a sell proposal takes qty (shares or 'all'), not notional_usd")
        handler, call = base._h_place_sell, {"symbol": symbol, "qty": args.get("qty", "all"), "reason": thesis}
    else:
        raise ToolError("side must be buy or sell")
    # queue=True: the handler runs every cap, then parks the call as a
    # proposal before its first broker mutation. bypass stays False, so this
    # can never be the executing path.
    with control.acting_as("mcp", queue=True):
        out = handler(call)
    return {
        "status": out.get("status"),
        "proposal": proposals.get(out["proposal_id"]) if out.get("proposal_id") else None,
        "note": "Nothing was sent to the broker. The user approves or declines this on the CROMAZ "
                "dashboard; every cap re-runs on approval.",
    }


def _exposed() -> dict:
    return {n: t for n, t in REGISTRY.items() if not t.write and n not in _UI_ONLY}


def tool_definitions() -> list[dict]:
    out = [{"name": t.name, "description": t.description, "inputSchema": t.parameters}
           for t in _exposed().values()]
    return out + [PROPOSE_TRADE]


def _text(payload: Any, *, error: bool = False) -> dict:
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call_tool(name: str, args: dict) -> dict:
    """An MCP CallToolResult. Tool failures are results with isError (the
    client's model reads them and re-thinks), not protocol errors."""
    tool = _exposed().get(name)
    try:
        # Everything runs as "mcp" with forced queueing: even a read tool
        # that somehow reached an order handler could only park a proposal.
        with control.acting_as("mcp", queue=True):
            if name == PROPOSE_TRADE["name"]:
                return _text(_propose_trade(args))
            return _text(tool.run(dict(args), ChatContext(emit=lambda e: None)))
    except ToolError as exc:
        return _text(str(exc), error=True)
    except Exception as exc:  # never kill the server over one call
        logger.exception("mcp tool {} crashed", name)
        return _text(f"internal error: {exc!r}", error=True)


def _error(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(msg: Any) -> dict | list | None:
    """One JSON-RPC message (or batch) in, the response out; None for
    notifications and client responses."""
    if isinstance(msg, list):
        return [r for r in (handle(m) for m in msg) if r is not None] or None
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error(None, -32600, "invalid request")
    method, mid = msg.get("method"), msg.get("id")
    if method is None or "id" not in msg:
        return None  # notification (e.g. notifications/initialized) or a response to us
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        return _error(mid, -32602, "params must be an object")
    if method == "initialize":
        # ponytail: tools-only subset is identical across spec versions, so
        # echo the client's version.
        version = params.get("protocolVersion") if isinstance(params.get("protocolVersion"), str) else DEFAULT_PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_definitions()}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name != PROPOSE_TRADE["name"] and name not in _exposed():
            return _error(mid, -32602, f"unknown tool: {name}")
        if not isinstance(args, dict):
            return _error(mid, -32602, "arguments must be an object")
        result = call_tool(name, args)
    else:
        return _error(mid, -32601, f"method not found: {method}")
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    from bot.db import init_db

    out = sys.stdout.buffer
    sys.stdout = sys.stderr  # a stray print() anywhere must not corrupt the protocol stream
    init_db()  # loguru's default sink is already stderr
    logger.info("cromaz MCP server ready ({} tools)", len(tool_definitions()))
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = _error(None, -32700, "parse error")
        else:
            try:
                reply = handle(msg)
            except Exception as exc:
                logger.exception("mcp request failed")
                reply = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, f"internal error: {exc!r}")
        if reply is not None:
            out.write((json.dumps(reply, default=str) + "\n").encode("utf-8"))
            out.flush()


if __name__ == "__main__":
    main()
