"""The Desk — agent loop behind the dashboard chat drawer.

Provider-agnostic in shape (mirrors the Sleeper "Booth"), local-Ollama in
practice. ``run`` drives one user message: model turn → dispatch read tools
immediately → stop at the first *write* tool and hand it to the user as a
confirmation card. ``resolve_pending`` runs or declines that action and
re-enters the loop. Sessions are in-process; the drawer keeps its own copy
of the transcript.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from loguru import logger
from sqlalchemy import desc, select

from bot import schedule as schedule_mod
from bot.config import (
    CHAT_MAX_STEPS,
    CHAT_TOOL_RESULT_MAX_CHARS,
    CHAT_TRANSCRIPT_MAX_CHARS,
    CORE_SYMBOL,
    CORE_TARGET_INVESTED_PCT,
    LLM_MAX_GROSS_EXPOSURE_PCT,
    LLM_MAX_POSITION_PCT,
    LLM_MAX_POSITIONS,
    LLM_MAX_SECTOR_EXPOSURE_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
    settings,
)
from bot.db import LLMRun, SessionLocal
from bot.llm import chat_tools, memory
from bot.llm import ollama_client as ollama
from bot.llm.tools import EARNINGS_BLACKOUT_DAYS, ToolError, _portfolio_snapshot
from bot.risk import appetite_profile
from bot.signals import regime as regime_mod

Emit = Callable[[dict], None]


@dataclass
class Pending:
    call: dict            # {id, name, args}
    summary: str
    remaining: list[dict]  # later tool calls from the same assistant turn
    done: list[dict]       # results already collected for that turn


@dataclass
class ChatSession:
    model: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    messages: list[dict] = field(default_factory=list)  # Ollama-native, no system
    pending: Pending | None = None
    created: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)


# ---------------------------------------------------------------------------
# System prompt — rebuilt per request from live state
# ---------------------------------------------------------------------------


def _book_line() -> str:
    try:
        snap = _portfolio_snapshot()
    except Exception as exc:
        return f"(live account unavailable right now: {exc.__class__.__name__})"
    parts = []
    for p in sorted(snap["positions"], key=lambda x: -x["market_value"]):
        chg = (p["market_price"] / p["avg_cost"] - 1) if p["avg_cost"] else 0.0
        parts.append(f"{p['ticker']} {chg:+.1%}")
    return (
        f"Equity ${snap['equity']:,.0f}, cash ${snap['cash']:,.0f}, buying power "
        f"${snap['buying_power']:,.0f}, {len(parts)} positions: {', '.join(parts) or 'none'}."
    )


def _last_run_line() -> str:
    with SessionLocal() as s:
        r = s.scalars(select(LLMRun).order_by(desc(LLMRun.started_at)).limit(1)).first()
    if not r:
        return "no routine has run yet"
    at = r.started_at.replace(tzinfo=timezone.utc) if r.started_at.tzinfo is None else r.started_at
    tail = (r.summary or r.error or "").strip().replace("\n", " ")[:300]
    return f"{r.routine} ({r.status}) at {at.isoformat(timespec='minutes')} — {tail or 'no summary'}"


def build_system_prompt() -> str:
    now = datetime.now(timezone.utc)
    ap = appetite_profile()
    regime = (regime_mod.latest() or {}).get("regime_label") or "unknown"
    nxt = schedule_mod.next_routines()
    next_line = f"{nxt[0]['name']} at {nxt[0]['next_fire_utc'][:16]} UTC" if nxt else "unknown"
    provider = settings.llm_provider
    model = settings.llm_model_codex if provider == "codex_oauth" else settings.llm_model
    return f"""You are the Desk — the trading assistant embedded in Matt's Cromaz dashboard for a paper Alpaca account that an LLM bot trades. Today is {now.date().isoformat()} ({now.isoformat(timespec='minutes')} UTC). Talk like a sharp, plain-spoken portfolio analyst who also runs the bot.

THE BOT: five scheduled routines run on {provider} / {model}, anchored to America/New_York — premarket 07:00 (research only, writes research_log.md), execute 09:30 (the only buy window), midday 13:00 (the only sell window: cuts losers past the dial's cut line, tightens stops on winners), close 16:00 (logs day P/L), weekly_review Fri 17:00 (post-mortem, proposes strategy edits). DRY_RUN={str(settings.dry_run).lower()}. Routines enabled={str(settings.llm_routines_enabled).lower()}. Next up: {next_line}. Last run: {_last_run_line()}.
Hard caps live in code, not prompts: max {LLM_MAX_POSITIONS} positions, gross exposure ≤ {LLM_MAX_GROSS_EXPOSURE_PCT:.0%}, cash reserve ≥ {LLM_MIN_CASH_RESERVE_PCT:.0%}, sector ≤ {LLM_MAX_SECTOR_EXPOSURE_PCT:.0%}, {EARNINGS_BLACKOUT_DAYS}-day earnings blackout on buys, 3-day wash window on re-entry buys, 120-char thesis. Risk-appetite dial (user-set) is {ap['label']} ({ap['level']:+d}): {LLM_MAX_POSITION_PCT * ap['position_pct_mult']:.1%} of equity per buy, {ap['max_new_per_day']} fresh name(s)/day, {ap['trailing_stop_pct']:.0%} trailing stop, cut losers at -{ap['midday_cut_pct']:.0%}. Market regime: {regime} (risk_off halves size and clamps fresh names to 1/day).
Signal feeds the bot reads: scraped news with VADER/FinBERT sentiment (every 15 min), House + Senate PTR disclosures (daily), 13F filings for 30 funds (weekly), daily closes, market regime (VIX / SPY MAs / 10Y-2Y / breadth), earnings calendar.

THE BOOK RIGHT NOW: {_book_line()}
CORE SLEEVE: code parks idle cash in {CORE_SYMBOL} (bot/core.py) up to ~{CORE_TARGET_INVESTED_PCT:.0%} invested with the picks, trims it as picks grow, and sells it to fund each bot buy — so a large {CORE_SYMBOL} line and low cash are by design. Treat it as cash-equivalent: it is not a pick, has no stop or cut, and the routines cannot trade it. Matt can turn it off with bot_settings core_sleeve_enabled=0.

HOW TO WORK
- Use tools for every number — never estimate prices, P/L or positions from memory. get_bot_status and get_portfolio answer most questions; get_llm_runs explains what a routine did and why; read_memory('research_log') has the bot's own notes.
- Market conditions: get_market_snapshot gives live index, haven and sector-ETF prices with 1d/5d/20d moves and breadth; add get_market_regime for the macro read and get_recent_news / web_search for the why. get_quotes prices any ticker, held or not.
- Rebalancing or "deploy cash" / "cash should be at most X%": get_portfolio reports cash_pct; dollars to deploy = cash − X% × equity. Pick names with a one-line thesis each, size them (mind the 25% sector cap and strategy.md), then make ONE place_trades call listing every order — Matt approves the whole plan on a single card. Do not stop at a plan when he asked for trades. If the market is closed the orders queue for the next open; say so and proceed.
- Keep tool results lean (small limits, one memory file at a time). Older tool results are trimmed from your context as the conversation grows, so gather what you need, then act.
- Be decisive and specific. Short prose or tight bullets; no headers, no preamble, no restating the question. Lead with the answer.
- Charts: when Matt asks to see, plot, chart or compare something over time, or when a trend IS the answer, call show_chart and then comment on the digest. Never paste raw point lists.
- Lookups: web_search for headlines the local feed lacks, fetch_page to read one, lookup_company for fundamentals.
- Changes: place_trade, place_trades, set_risk_appetite, set_trailing_stop, cancel_order, append_research_note, edit_strategy and run_routine change the real bot or account. Only call them when Matt clearly asked for the change. Each opens a confirmation card he must approve — never say it is done until the tool result says so; if he declines, drop it. For strategy edits, read_memory('strategy') first and quote the passage verbatim.
- The dashboard refreshes itself after any change. open_page moves Matt to a page when that helps.
- Opinions are welcome: assess positions, theses and rules against the numbers and strategy.md, say what you would do and why, and flag uncertainty. It is a paper account for learning; say so if asked about real money.

STRATEGY.MD (the bot's rulebook — hand-authored, the routines obey it):
{memory.read('strategy').strip()}
"""


# ---------------------------------------------------------------------------
# Loop
# ---------------------------------------------------------------------------


def _result(call: dict, output: Any, is_error: bool = False) -> dict:
    return {"id": call["id"], "name": call["name"], "output": output, "is_error": is_error}


def cap_output(out: Any, cap: int = CHAT_TOOL_RESULT_MAX_CHARS) -> Any:
    """Bound one tool result so a single call cannot eat the context window.
    A dict whose bulk is a ``content``/``text`` string keeps the TAIL of it
    (memory files are append-only, newest last); anything else is cut with a
    note that tells the model how to ask for less."""
    if isinstance(out, dict):
        for key in ("content", "text"):
            v = out.get(key)
            if isinstance(v, str) and len(v) > cap:
                return {**out, key: f"[…{len(v) - cap:,} earlier chars trimmed for context…]\n" + v[-cap:],
                        "truncated": True}
    s = out if isinstance(out, str) else json.dumps(out, default=str)
    if len(s) <= cap:
        return out
    return s[:cap] + f"\n…[truncated {len(s) - cap:,} chars — call again with a smaller limit / narrower filter]"


def _transcript_chars(messages: list[dict]) -> int:
    return sum(len(json.dumps(m, default=str)) for m in messages)


def compact(messages: list[dict], budget: int = CHAT_TRANSCRIPT_MAX_CHARS, keep_last: int = 2) -> int:
    """Stub the oldest tool outputs until the transcript fits ``budget``.
    Structure is untouched — every assistant tool_call keeps its matching
    tool message — so the chat template stays valid. Returns how many were
    stubbed."""
    if _transcript_chars(messages) <= budget:
        return 0
    idx = [i for i, m in enumerate(messages)
           if m.get("role") == "tool" and not str(m.get("content", "")).startswith("[trimmed ")]
    stubbed = 0
    for i in (idx[:-keep_last] if keep_last else idx):
        m = messages[i]
        m["content"] = (f"[trimmed {len(m.get('content') or ''):,}-char result of {m.get('tool_name')} "
                        "to save context — call it again if you still need it]")
        stubbed += 1
        if _transcript_chars(messages) <= budget:
            break
    return stubbed


# Read tools whose result the drawer renders as a tile (TrendSpider-style).
_TILE_TOOLS = frozenset({"review_trade"})


def _run_read(tool: chat_tools.ChatTool, call: dict, ctx: chat_tools.ChatContext, emit: Emit, results: list[dict]) -> None:
    label = tool.label(call["args"])
    emit({"t": "tool", "name": call["name"], "status": "start", "label": label})
    t0 = time.monotonic()
    try:
        out = cap_output(tool.run(call["args"], ctx))
        results.append(_result(call, out))
        done = {"t": "tool", "name": call["name"], "status": "done", "label": label,
                "ms": round((time.monotonic() - t0) * 1000)}
        if call["name"] in _TILE_TOOLS:  # the drawer renders these as a tile
            done["result"] = out
        emit(done)
    except ToolError as exc:
        results.append(_result(call, f"Tool refused: {exc}", True))
        emit({"t": "tool", "name": call["name"], "status": "error", "label": label, "message": str(exc)})
    except Exception as exc:
        logger.exception("desk tool {} crashed: {}", call["name"], exc)
        results.append(_result(call, f"Internal error: {exc!r}", True))
        emit({"t": "tool", "name": call["name"], "status": "error", "label": label, "message": repr(exc)[:200]})


def _stage_write(session: ChatSession, tool: chat_tools.ChatTool, call: dict, remaining: list[dict],
                 results: list[dict], emit: Emit) -> bool:
    """Validate a write and park it as ``pending``. Returns True when the
    loop must stop and wait for the user; False when the call was rejected
    outright (error result appended) and the loop may continue."""
    label = tool.label(call["args"])
    try:
        summary = tool.describe(call["args"])  # type: ignore[misc]
    except ToolError as exc:
        results.append(_result(call, f"Invalid action: {exc}", True))
        emit({"t": "tool", "name": call["name"], "status": "error", "label": label, "message": str(exc), "write": True})
        return False
    except Exception as exc:
        logger.exception("desk describe {} crashed: {}", call["name"], exc)
        results.append(_result(call, f"Internal error: {exc!r}", True))
        emit({"t": "tool", "name": call["name"], "status": "error", "label": label, "message": repr(exc)[:200], "write": True})
        return False
    session.pending = Pending(call=call, summary=summary, remaining=remaining, done=results)
    emit({"t": "confirm", "id": call["id"], "tool": call["name"], "label": label,
          "input": call["args"], "summary": summary})
    return True


def _dispatch(session: ChatSession, calls: list[dict], results: list[dict],
              ctx: chat_tools.ChatContext, emit: Emit) -> bool:
    """Run ``calls`` in order. Returns True if the loop parked on a write."""
    for i, call in enumerate(calls):
        tool = chat_tools.get(call["name"])
        if tool is None:
            results.append(_result(call, f"Unknown tool {call['name']!r}", True))
            continue
        if tool.write:
            if _stage_write(session, tool, call, calls[i + 1:], results, emit):
                return True
            continue
        _run_read(tool, call, ctx, emit, results)
    return False


def run(session: ChatSession, emit: Emit, cancel: threading.Event | None = None,
        ctx: chat_tools.ChatContext | None = None) -> None:
    cancel = cancel or threading.Event()
    ctx = ctx or chat_tools.ChatContext(emit=emit)
    tools = chat_tools.definitions()
    system = build_system_prompt()
    retried_length = False
    for _step in range(CHAT_MAX_STEPS):
        if cancel.is_set():
            break
        compact(session.messages)
        try:
            turn = ollama.chat(
                model=session.model, system=system, messages=session.messages, tools=tools,
                on_text=lambda d: emit({"t": "text", "d": d}),
                on_thinking=lambda d: emit({"t": "thinking", "d": d}),
                cancel=cancel,
            )
        except ollama.Cancelled:
            break
        except ollama.OllamaError as exc:
            emit({"t": "error", "message": str(exc)})
            break
        cut = getattr(turn, "done_reason", "") == "length"
        if cut and not turn.tool_calls and not turn.text.strip():
            # The window filled mid-thought and nothing usable came back (the
            # 2026-09-14 silent stop). Squeeze the transcript and retry once.
            if retried_length:
                emit({"t": "error", "message": "Ran out of context twice — start a new chat or ask a narrower question."})
                break
            retried_length = True
            n = compact(session.messages, budget=CHAT_TRANSCRIPT_MAX_CHARS // 2, keep_last=1)
            logger.warning("desk turn hit the context window with no output; stubbed {} tool result(s), retrying", n)
            emit({"t": "error", "message": f"Ran out of context mid-thought — trimmed {n} older tool result(s), retrying."})
            continue
        session.messages.append(turn.assistant_message)
        if cut and turn.text.strip():
            emit({"t": "text", "d": "\n\n(cut off — context window full; say “continue” for the rest)"})
        if not turn.tool_calls:
            break
        results: list[dict] = []
        if _dispatch(session, turn.tool_calls, results, ctx, emit):
            return  # waiting on the confirmation card; no invalidate yet
        session.messages.extend(ollama.tool_result_messages(results))
    else:
        emit({"t": "text", "d": "\n\n(Stopped after too many tool steps.)"})
    if ctx.changed:
        emit({"t": "invalidate"})


def resolve_pending(session: ChatSession, approved: bool, emit: Emit,
                    cancel: threading.Event | None = None) -> None:
    p = session.pending
    if p is None:
        emit({"t": "error", "message": "Nothing is waiting for confirmation."})
        return
    session.pending = None
    ctx = chat_tools.ChatContext(emit=emit)
    tool = chat_tools.get(p.call["name"])
    results = list(p.done)
    if not approved or tool is None:
        results.append(_result(p.call, "The user declined this action. Do not retry it unless asked."))
    else:
        label = tool.label(p.call["args"])
        emit({"t": "tool", "name": p.call["name"], "status": "start", "label": label, "write": True})
        try:
            out = cap_output(tool.run(p.call["args"], ctx))
            results.append(_result(p.call, out))
            emit({"t": "tool", "name": p.call["name"], "status": "done", "label": label, "write": True, "result": out})
        except ToolError as exc:
            results.append(_result(p.call, f"Action failed: {exc}", True))
            emit({"t": "tool", "name": p.call["name"], "status": "error", "label": label, "message": str(exc), "write": True})
        except Exception as exc:
            logger.exception("desk write {} crashed: {}", p.call["name"], exc)
            results.append(_result(p.call, f"Internal error: {exc!r}", True))
            emit({"t": "tool", "name": p.call["name"], "status": "error", "label": label, "message": repr(exc)[:200], "write": True})
    # Any further calls from the same assistant turn: reads run now, the next
    # write parks again.
    if _dispatch(session, p.remaining, results, ctx, emit):
        if ctx.changed:
            emit({"t": "invalidate"})
        return
    session.messages.extend(ollama.tool_result_messages(results))
    run(session, emit, cancel, ctx)


def abandon_pending(session: ChatSession) -> None:
    """A new user message supersedes an unconfirmed action. Close the dangling
    tool calls so the transcript the model sees stays well-formed."""
    p = session.pending
    if p is None:
        return
    session.pending = None
    results = list(p.done)
    for call in [p.call, *p.remaining]:
        results.append(_result(call, "Cancelled: the user moved on without confirming."))
    session.messages.extend(ollama.tool_result_messages(results))
