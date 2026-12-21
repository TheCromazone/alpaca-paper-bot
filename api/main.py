"""Read-only JSON API over the trading SQLite DB.

Exposes endpoints the Next.js dashboard consumes. CORS is scoped to localhost.
The hosted dashboard reaches it through a tunnel (Vercel → Tailscale Funnel),
and anything that arrives through a proxy must carry X-Api-Key (see
``TunnelKeyMiddleware``).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import selectinload

from bot import schedule as schedule_mod
from bot.company import get_profile
from bot.config import (
    LLM_MAX_GROSS_EXPOSURE_PCT,
    LLM_MAX_POSITIONS,
    LLM_MAX_SECTOR_EXPOSURE_PCT,
    LLM_MIN_CASH_RESERVE_PCT,
    LLM_MAX_POSITION_PCT,
    settings,
)
from bot.db import (
    BotSetting,
    Decision,
    EarningsCalendar,
    EarningsHistory,
    JobRun,
    LLMRun,
    MarketRegime,
    NewsItem,
    PortfolioSnapshot,
    Position,
    PriceHistory,
    SessionLocal,
    Signal,
    Trade,
    init_db,
    set_setting,
)
from bot.llm import chat_agent, ollama_client
from bot.llm import memory as llm_memory
from bot.llm.tools import EARNINGS_BLACKOUT_DAYS
from bot.risk import RISK_APPETITE_KEY, appetite_profile
from bot.manual_trade import ManualTradeError, manual_trade
from bot.performance import (
    benchmark_since_inception,
    bought_today,
    despike_equity,
    realized_performance,
    signal_attribution,
)

# Lazy import — `AlpacaClient.__init__` constructs an SDK client on each
# instance so we keep one alive at module scope for the API's live calls.
from bot.alpaca_client import AlpacaClient

_alpaca_singleton: AlpacaClient | None = None

# Dev checkouts run with placeholder keys (`.env` → ALPACA_API_KEY=dev-placeholder,
# or the .env.example value). There's no point paying a doomed auth round-trip —
# or a 30s timeout if the network is down — on every dashboard poll, so the
# live-first endpoints go straight to their DB fallback. Real keys never match.
_PLACEHOLDER_KEY_PREFIXES = ("dev-placeholder", "your_alpaca")


def _alpaca() -> AlpacaClient:
    """One-shot Alpaca client per FastAPI worker. Cheap to construct but
    we still cache it so we don't pay TCP/TLS handshake cost on every
    `/positions` poll (10s cadence). Raises on placeholder credentials;
    every caller already treats an exception as "use the DB fallback"."""
    global _alpaca_singleton
    key = settings.alpaca_api_key.strip().lower()
    if not key or key.startswith(_PLACEHOLDER_KEY_PREFIXES):
        raise RuntimeError("Alpaca credentials are dev placeholders; serving DB fallback")
    if _alpaca_singleton is None:
        _alpaca_singleton = AlpacaClient()
    return _alpaca_singleton


_TRADE_LOG_LINE = re.compile(
    # Match BUY or MANUAL BUY lines from memory/trade_log.md and extract
    # the ticker + thesis text. Examples (from real history):
    #   - 2026-04-28T13:30:33 | BUY  RTX    qty=  14.0000 ... thesis: text
    #   - 2026-05-01T22:28:32 | MANUAL BUY  AAPL   qty= ... note: text
    r"^- (?P<ts>\S+)\s+\|\s+(?:MANUAL\s+)?(?P<side>BUY|SELL)\s+(?P<ticker>\S+).*?(?:thesis|reason|note):\s*(?P<reason>.+)$",
    re.MULTILINE,
)


def _trade_log_thesis_index() -> dict[str, dict]:
    """Parse memory/trade_log.md into {ticker → {ts, side, reason}} keyed by
    the most recent BUY for each ticker. Used as a fallback when the local
    Decision table doesn't have a row (positions opened before the
    place_buy handler started writing Decisions). Read on every call —
    the file is small (<64KB cap) and changes infrequently.
    """
    try:
        text = llm_memory.read("trade_log")
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for m in _TRADE_LOG_LINE.finditer(text):
        side = m.group("side")
        if side != "BUY":
            continue
        ticker = m.group("ticker").upper()
        # Latest wins — entries are append-only, last match per ticker is freshest.
        out[ticker] = {
            "ts": m.group("ts"),
            "reason": m.group("reason").strip(),
            "side": side,
        }
    return out

app = FastAPI(title="Alpaca Trading Bot API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
    ],
    allow_credentials=False,
    # `POST` is required for the dashboard's manual trade panel
    # (`POST /trade/manual`). Everything else is read-only `GET`.
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_PROXY_HEADERS = (b"x-forwarded-for", b"forwarded", b"x-real-ip",
                  b"cf-connecting-ip", b"tailscale-funnel-request")


class TunnelKeyMiddleware:
    """Require X-Api-Key on any request that didn't come straight from this PC.

    The hosted dashboard arrives via Vercel → Tailscale Funnel, which brings a
    non-loopback Host and forwarding headers. The local :3001 dashboard,
    Playwright and scripts hit 127.0.0.1:8765 directly and stay open. Fails
    closed: with API_TOKEN unset every proxied request is refused. Pure ASGI
    (not @app.middleware) so the Desk's SSE stream and disconnect detection
    pass through untouched.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        host = headers.get(b"host", b"").decode("latin-1").rsplit(":", 1)[0]
        direct = host in _LOOPBACK_HOSTS and not any(h in headers for h in _PROXY_HEADERS)
        token = settings.api_token.encode()
        if direct or (token and hmac.compare_digest(headers.get(b"x-api-key", b""), token)):
            return await self.app(scope, receive, send)
        await JSONResponse({"detail": "unauthorized"}, status_code=401)(scope, receive, send)


app.add_middleware(TunnelKeyMiddleware)

init_db()


def _iso_utc(dt: datetime | None) -> str | None:
    """Serialize a stored datetime as an explicit-UTC ISO string.

    Bot-side writes use ``datetime.now(timezone.utc)``, but SQLite strips the
    tz info on read so datetimes come back naive. If we emit those naive, the
    browser parses them as *local* time, breaking countdowns and "time ago"
    labels. We always tag them as UTC on the way out of the API.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


@app.get("/health")
def health() -> dict:
    return {"ok": True, "now": _iso_utc(datetime.now(timezone.utc))}


@app.get("/risk/limits")
def risk_limits() -> dict:
    """Machine-readable limits used by both order validation and dashboard.

    Exposing the code-owned policy prevents UI labels from drifting away from
    the actual trust-boundary checks.
    """
    return {
        "max_position_pct": LLM_MAX_POSITION_PCT,
        "max_positions": LLM_MAX_POSITIONS,
        "max_gross_exposure_pct": LLM_MAX_GROSS_EXPOSURE_PCT,
        "min_cash_reserve_pct": LLM_MIN_CASH_RESERVE_PCT,
        "max_sector_exposure_pct": LLM_MAX_SECTOR_EXPOSURE_PCT,
        "earnings_blackout_days": EARNINGS_BLACKOUT_DAYS,
    }


def _appetite_payload() -> dict:
    """Current dial level + the effective caps it produces. Shared by GET
    and POST so the dashboard can render from either response identically."""
    profile = appetite_profile()
    with SessionLocal() as s:
        row = s.get(BotSetting, RISK_APPETITE_KEY)
    return {
        "level": profile["level"],
        "label": profile["label"],
        "stance": profile["stance"],
        "effective": {
            "max_position_pct": round(LLM_MAX_POSITION_PCT * profile["position_pct_mult"], 4),
            "max_new_per_day": profile["max_new_per_day"],
            "trailing_stop_pct": profile["trailing_stop_pct"],
            "midday_cut_pct": profile["midday_cut_pct"],
            "picks_max_pct": profile["picks_max_pct"],
        },
        "updated_at": _iso_utc(row.updated_at) if row else None,
    }


@app.get("/bot/appetite")
def get_appetite() -> dict:
    return _appetite_payload()


class AppetiteRequest(BaseModel):
    level: int = Field(..., ge=-2, le=2)


@app.post("/bot/appetite")
def post_appetite(req: AppetiteRequest) -> dict:
    """Set the risk-appetite dial. Takes effect on the next order the tool
    layer validates — no bot restart needed (it re-reads per call)."""
    set_setting(RISK_APPETITE_KEY, str(req.level))
    return _appetite_payload()


@app.get("/portfolio/summary")
def portfolio_summary() -> dict:
    """Live portfolio snapshot — calls Alpaca directly so the dashboard
    always shows truth, with the local DB as a fallback if Alpaca is
    unreachable. Pre-Apr-30 this read from ``PortfolioSnapshot``, but the
    quant-tick retirement orphaned the only writer for that table; positions
    drifted 7+ days out of date. Now we hit Alpaca live and only fall back
    to the snapshot if the network call fails.
    """
    from bot.config import SECTOR_MAP

    # Benchmark (bot vs SPY since inception) — derived from the snapshot
    # series, so it's available regardless of the live/fallback branch below.
    with SessionLocal() as _bs:
        bench = benchmark_since_inception(_bs)

    try:
        acct = _alpaca().account()
        live_positions = _alpaca().positions()
        # Same rule as the sync's snapshot mark: the held SPY position's last
        # trade; the IEX quote midpoint only when SPY isn't held.
        spy_close: float | None = next((p.market_price for p in live_positions if p.symbol == "SPY"), None)
        if not spy_close:
            try:
                spy_close = _alpaca().latest_quotes(["SPY"]).get("SPY")
            except Exception:
                pass

        sectors: dict[str, float] = {}
        for p in live_positions:
            sec = SECTOR_MAP.get(p.symbol, "Other")
            sectors[sec] = sectors.get(sec, 0.0) + p.market_value
        total_unrealized = sum(p.unrealized_pl for p in live_positions)
        return {
            "equity": acct.equity,
            "cash": acct.cash,
            "buying_power": acct.buying_power,
            "invested": acct.equity - acct.cash,
            "unrealized_pnl": total_unrealized,
            "spy_close": spy_close,
            "bot_return_pct": bench.get("bot_return_pct"),
            "spy_return_pct": bench.get("spy_return_pct"),
            "alpha_pct": bench.get("alpha_pct"),
            "inception_at": bench.get("inception_at"),
            "as_of": _iso_utc(datetime.now(timezone.utc)),
            "source": "alpaca_live",
            "position_count": len(live_positions),
            "sector_breakdown": [
                {
                    "sector": k,
                    "market_value": round(v, 2),
                    "weight": round(v / acct.equity, 4) if acct.equity else 0,
                }
                for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])
            ],
        }
    except Exception as exc:
        # Network blip / Alpaca downtime — fall back to the most recent
        # local snapshot so the dashboard doesn't go blank.
        from loguru import logger as _logger
        _logger.warning("portfolio_summary live-fetch failed, falling back to DB: {}", exc)
        with SessionLocal() as s:
            latest = s.scalars(
                select(PortfolioSnapshot).order_by(desc(PortfolioSnapshot.at)).limit(1)
            ).first()
            if not latest:
                raise HTTPException(503, f"Alpaca unreachable and no snapshot: {exc}")
            positions = s.scalars(select(Position)).all()
            sectors: dict[str, float] = {}
            for p in positions:
                sec = SECTOR_MAP.get(p.ticker, "Other")
                sectors[sec] = sectors.get(sec, 0.0) + p.market_value
            total_unrealized = sum(p.unrealized_pnl for p in positions)
            return {
                "equity": latest.equity,
                "cash": latest.cash,
                "buying_power": latest.buying_power,
                "invested": latest.equity - latest.cash,
                "unrealized_pnl": total_unrealized,
                "spy_close": latest.spy_close,
                "bot_return_pct": bench.get("bot_return_pct"),
                "spy_return_pct": bench.get("spy_return_pct"),
                "alpha_pct": bench.get("alpha_pct"),
                "inception_at": bench.get("inception_at"),
                "as_of": _iso_utc(latest.at),
                "source": "db_fallback",
                "position_count": len(positions),
                "sector_breakdown": [
                    {"sector": k, "market_value": round(v, 2),
                     "weight": round(v / latest.equity, 4) if latest.equity else 0}
                    for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])
                ],
            }


@app.get("/portfolio/history")
def portfolio_history(days: int = Query(30, ge=1, le=365)) -> list[dict]:
    """Equity history + SPY close for P&L vs SPY. Glitch snapshots are
    filtered out (see bot.performance.despike_equity) so charts and
    drawdown stats reflect the market, not broker sync hiccups."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        rows = s.scalars(
            select(PortfolioSnapshot)
            .where(PortfolioSnapshot.at >= since)
            .order_by(PortfolioSnapshot.at)
        ).all()
    return [
        {"at": _iso_utc(r.at), "equity": r.equity, "spy_close": r.spy_close}
        for r in despike_equity(rows)
    ]


@app.get("/performance/summary")
def performance_summary() -> dict:
    """The bot's scorecard: alpha vs SPY since inception + realized-trade stats.

    ``benchmark`` answers the project's core question — did the bot beat the
    market — from the equity-vs-SPY snapshot series. ``realized`` is the
    FIFO-matched closed-lot record (hit rate, profit factor, avg win/loss in
    dollars and percent, best/worst trade, and the most recent closed lots
    paired with their entry thesis + exit reason). ``signal_attribution`` is
    the best-effort per-signal-kind P&L rollup (additive field — existing
    dashboard types are untouched). All read-only; no Alpaca calls, no
    orders. Datetimes inside are already explicit-UTC ISO strings — the
    performance module tags them via its ``_aware`` helper (same contract as
    ``_iso_utc``).
    """
    with SessionLocal() as s:
        return {
            "benchmark": benchmark_since_inception(s),
            "realized": realized_performance(s, recent_limit=12),
            "signal_attribution": signal_attribution(s),
        }


@app.get("/positions")
def positions() -> list[dict]:
    """Live Alpaca positions enriched with the bot's reasoning from the
    local Decision table. Each row carries the LATEST buy thesis for that
    ticker so the dashboard can show "why do we own this?" inline.
    Falls back to the local Position table only if Alpaca is unreachable.
    """
    # LLM-era stop math: each position trails by its own ``trail_pct`` (set
    # when midday tightens a winner) or the default 10% — not the retired
    # quant strategy's 7% ``TRAILING_STOP_PCT``.
    from bot.config import LLM_TRAILING_STOP_PCT, SECTOR_MAP

    try:
        live = _alpaca().positions()
        # Pull every Decision for the symbols we hold so we can attach
        # the latest BUY reason. Cheaper than per-symbol queries — one
        # IN-list select.
        held_symbols = [p.symbol for p in live]
        latest_buys: dict[str, Decision] = {}
        latest_trades: dict[str, Trade] = {}
        # Fallback theses parsed from memory/trade_log.md for positions
        # opened before the place_buy handler started writing Decisions.
        log_theses = _trade_log_thesis_index()
        if held_symbols:
            with SessionLocal() as s:
                rows = s.scalars(
                    select(Decision)
                    .where(Decision.ticker.in_(held_symbols))
                    .where(Decision.action.in_(["buy", "manual_buy"]))
                    .order_by(desc(Decision.at))
                ).all()
                for d in rows:
                    if d.ticker not in latest_buys:
                        latest_buys[d.ticker] = d
                trade_rows = s.scalars(
                    select(Trade)
                    .where(Trade.ticker.in_(held_symbols))
                    .where(Trade.side == "buy")
                    .order_by(desc(Trade.submitted_at))
                ).all()
                for t in trade_rows:
                    if t.ticker not in latest_trades:
                        latest_trades[t.ticker] = t
            # Local-DB Position rows for stop info (peak_price, stop_order_id).
            with SessionLocal() as s:
                bought = bought_today(s)
                local_pos = {
                    p.ticker: p
                    for p in s.scalars(select(Position)).all()
                }
        else:
            local_pos, bought = {}, {}

        out = []
        for p in sorted(live, key=lambda x: -x.market_value):
            local = local_pos.get(p.symbol)
            peak = (local.peak_price if local else None) or p.market_price
            trail = (local.trail_pct if local else None) or LLM_TRAILING_STOP_PCT
            stop_price = peak * (1 - trail) if peak else 0
            d = latest_buys.get(p.symbol)
            t = latest_trades.get(p.symbol)
            # Resolve thesis: prefer the structured Decision row; fall back
            # to a parsed line from trade_log.md for legacy positions whose
            # buy pre-dates the Decision-writing place_buy.
            thesis: str | None = d.reason if d else None
            decision_action: str | None = d.action if d else None
            decision_at: str | None = _iso_utc(d.at) if d else None
            if thesis is None:
                log_entry = log_theses.get(p.symbol)
                if log_entry:
                    thesis = log_entry["reason"]
                    decision_action = "buy"
                    decision_at = log_entry["ts"]  # ISO string already
            out.append({
                "ticker": p.symbol,
                "sector": SECTOR_MAP.get(p.symbol, "Other"),
                "qty": p.qty,
                "avg_cost": p.avg_entry_price,
                "market_price": p.market_price,
                "market_value": p.market_value,
                "unrealized_pnl": p.unrealized_pl,
                "unrealized_pct": ((p.market_price / p.avg_entry_price) - 1) if p.avg_entry_price else 0,
                "peak_price": peak,
                "stop_price": stop_price,
                "distance_to_stop_pct": ((p.market_price - stop_price) / p.market_price) if p.market_price else 0,
                "opened_at": _iso_utc(t.submitted_at) if t else None,
                "updated_at": _iso_utc(datetime.now(timezone.utc)),
                # Trading rationale + provenance
                "thesis": thesis,
                "decision_at": decision_at,
                "decision_action": decision_action,
                "stop_order_id": local.stop_order_id if local else None,
                "bought_today": bought.get(p.symbol),
            })
        return out
    except Exception as exc:
        from loguru import logger as _logger
        _logger.warning("/positions live-fetch failed, falling back to DB: {}", exc)
        # Original DB-only path (keeps the dashboard alive in degraded mode).
        with SessionLocal() as s:
            rows = s.scalars(select(Position).order_by(desc(Position.market_value))).all()
            bought = bought_today(s)
            out = []
            for p in rows:
                stop_price = p.peak_price * (1 - (p.trail_pct or LLM_TRAILING_STOP_PCT)) if p.peak_price else 0
                d = s.scalars(
                    select(Decision)
                    .where(Decision.ticker == p.ticker)
                    .where(Decision.action.in_(["buy", "manual_buy"]))
                    .order_by(desc(Decision.at))
                    .limit(1)
                ).first()
                out.append({
                    "ticker": p.ticker,
                    "sector": SECTOR_MAP.get(p.ticker, "Other"),
                    "qty": p.qty,
                    "avg_cost": p.avg_cost,
                    "market_price": p.market_price,
                    "market_value": p.market_value,
                    "unrealized_pnl": p.unrealized_pnl,
                    "unrealized_pct": ((p.market_price / p.avg_cost) - 1) if p.avg_cost else 0,
                    "peak_price": p.peak_price,
                    "stop_price": stop_price,
                    "distance_to_stop_pct": ((p.market_price - stop_price) / p.market_price) if p.market_price else 0,
                    "opened_at": _iso_utc(p.opened_at),
                    "updated_at": _iso_utc(p.updated_at),
                    "thesis": d.reason if d else None,
                    "decision_at": _iso_utc(d.at) if d else None,
                    "decision_action": d.action if d else None,
                    "stop_order_id": p.stop_order_id,
                    "bought_today": bought.get(p.ticker),
                })
        return out


@app.get("/trades")
def trades(limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    """Recent trades, merging:
      1. Local ``Trade`` rows (LLM/manual entries — carry thesis + composite).
      2. Alpaca's filled closed orders from the last 30 days that *aren't*
         already in the local table — this is how trailing-stop SELL fills
         and any other auxiliary orders Alpaca executed on our behalf show
         up on the dashboard. They carry no thesis (the LLM didn't place
         them) but they're tagged ``source: "alpaca_fill"`` and a synthetic
         ``reason`` line that explains the order type.
    """
    with SessionLocal() as s:
        rows = s.scalars(
            select(Trade).options(selectinload(Trade.decisions)).order_by(desc(Trade.submitted_at)).limit(limit)
        ).all()
        local: list[dict] = []
        local_ids: set[str] = set()
        for t in rows:
            decision = next((d for d in t.decisions), None)
            if t.alpaca_order_id:
                local_ids.add(t.alpaca_order_id)
            local.append({
                "id": t.id,
                "ticker": t.ticker,
                "side": t.side,
                "qty": t.qty,
                "price": t.price,
                "notional": t.notional,
                "status": t.status,
                "dry_run": t.dry_run,
                "submitted_at": _iso_utc(t.submitted_at),
                "filled_at": _iso_utc(t.filled_at),
                "reason": decision.reason if decision else None,
                "composite_score": decision.composite_score if decision else None,
                "score_breakdown": decision.score_breakdown if decision else None,
                "action": decision.action if decision else None,
                "sleeve": t.sleeve,
                "source": "local",
            })

    # Merge in Alpaca's recent closed orders (best effort — degrade to local
    # only if Alpaca is unreachable). Negative IDs are synthetic so the React
    # `key` prop stays unique alongside the local rows.
    alpaca_rows: list[dict] = []
    try:
        closed = _alpaca().closed_orders(days=30, limit=200)
    except Exception:
        closed = []
    for i, o in enumerate(closed):
        if o.get("id") and o["id"] in local_ids:
            continue  # already represented as a local Trade row
        otype = (o.get("type") or "").lower()
        side = (o.get("side") or "").lower()
        # Synthesize a human-readable reason so the user knows *why* this
        # order existed. Trailing-stop fills are the main thing the user
        # asked to "be seen" in the dashboard.
        if otype == "trailing_stop":
            reason = "Alpaca trailing-stop fill (10% from peak — auto risk control)"
        elif otype == "stop":
            reason = "Alpaca hard stop fill"
        elif otype == "limit":
            reason = "Alpaca limit fill"
        elif side == "sell":
            reason = "Alpaca SELL (filled outside the LLM bot)"
        else:
            reason = "Alpaca fill (placed outside the LLM bot)"
        alpaca_rows.append({
            "id": -1000 - i,  # synthetic negative id, won't collide
            "ticker": o.get("symbol") or "",
            "side": side or "buy",
            "qty": o.get("qty") or 0,
            "price": o.get("price") or 0,
            "notional": o.get("notional") or 0,
            "status": o.get("status") or "filled",
            "dry_run": False,
            "submitted_at": o.get("submitted_at"),
            "filled_at": o.get("filled_at"),
            "reason": reason,
            "composite_score": None,
            "score_breakdown": None,
            "action": None,
            "source": "alpaca_fill",
            "order_type": otype,
        })

    merged = local + alpaca_rows
    # Sort by submitted_at desc; treat None as far past so nothing crashes.
    merged.sort(
        key=lambda r: r.get("submitted_at") or "",
        reverse=True,
    )
    return merged[:limit]


@app.get("/decisions")
def decisions(limit: int = 100, action: Optional[str] = None) -> list[dict]:
    with SessionLocal() as s:
        q = select(Decision).order_by(desc(Decision.at)).limit(limit)
        if action:
            q = select(Decision).where(Decision.action == action).order_by(desc(Decision.at)).limit(limit)
        rows = s.scalars(q).all()
    return [
        {
            "id": d.id,
            "at": _iso_utc(d.at),
            "ticker": d.ticker,
            "action": d.action,
            "composite_score": d.composite_score,
            "score_breakdown": d.score_breakdown,
            "reason": d.reason,
            "dry_run": d.dry_run,
            "trade_id": d.trade_id,
        }
        for d in rows
    ]


@app.get("/news")
def news(limit: int = Query(50, ge=1, le=200), ticker: Optional[str] = None) -> list[dict]:
    with SessionLocal() as s:
        q = select(NewsItem).order_by(desc(NewsItem.published_at)).limit(limit)
        rows = s.scalars(q).all()
        if ticker:
            rows = [r for r in rows if r.tickers and ticker in r.tickers]
    return [
        {
            "id": r.id,
            "title": r.title,
            "url": r.url,
            "summary": r.summary,
            "source": r.source,
            "published_at": _iso_utc(r.published_at),
            "tickers": r.tickers or [],
            "vader_score": r.vader_score,
            "sentiment_label": _label_for(r.vader_score),
            "finbert_label": r.finbert_label,
        }
        for r in rows
    ]


def _label_for(v: Optional[float]) -> str:
    if v is None:
        return "neutral"
    if v >= 0.2:
        return "positive"
    if v <= -0.2:
        return "negative"
    return "neutral"


@app.get("/regime/today")
def regime_today() -> dict:
    """Latest macro snapshot. Returns 404 if the regime job hasn't run yet."""
    with SessionLocal() as s:
        row = s.scalars(
            select(MarketRegime).order_by(desc(MarketRegime.as_of)).limit(1)
        ).first()
    if not row:
        raise HTTPException(404, "no regime snapshot yet")
    return {
        "as_of": _iso_utc(row.as_of),
        "vix": row.vix,
        # The session the VIX close belongs to (null on snapshots older than
        # 2026-11-09): the snapshot time alone hid a 2-session-old VIX.
        "vix_date": (row.meta or {}).get("vix_date"),
        "vix_5d_change": row.vix_5d_change,
        "spy_trend": row.spy_trend,
        # SPY's last close vs its 200d MA (null before 2026-11-22): below zero
        # voids the label's uptrend bonus.
        "spy_vs_200d": (row.meta or {}).get("spy_vs_200d"),
        "t10y2y": row.t10y2y,
        "breadth_pct": row.breadth_pct,
        "regime_label": row.regime_label,
    }


@app.get("/earnings/upcoming")
def earnings_upcoming(days: int = Query(14, ge=1, le=60)) -> list[dict]:
    """Next N days of earnings reports for universe tickers, plus the
    last-4-quarter surprise % per ticker."""
    # Calendar rows are stamped 00:00 UTC of the report date, so compare
    # against the start of today (ET date) — `>= now` hid same-day reporters
    # for the whole session they report in.
    from zoneinfo import ZoneInfo
    et_today = datetime.now(ZoneInfo("America/New_York")).date()
    today = datetime(et_today.year, et_today.month, et_today.day)
    cutoff = today + timedelta(days=days)
    with SessionLocal() as s:
        rows = s.scalars(
            select(EarningsCalendar)
            .where(EarningsCalendar.report_date >= today)
            .where(EarningsCalendar.report_date <= cutoff)
            .order_by(EarningsCalendar.report_date.asc())
        ).all()
        # One row per ticker (earliest) — older refreshes left duplicates.
        seen: set[str] = set()
        rows = [r for r in rows if not (r.ticker in seen or seen.add(r.ticker))]
        out = []
        for r in rows:
            history = s.scalars(
                select(EarningsHistory)
                .where(EarningsHistory.ticker == r.ticker)
                .order_by(desc(EarningsHistory.quarter))
                .limit(4)
            ).all()
            out.append({
                "ticker": r.ticker,
                "report_date": _iso_utc(r.report_date),
                "time_of_day": r.time_of_day,
                "eps_estimate": r.eps_estimate,
                "last_4_surprise_pcts": [h.surprise_pct for h in history],
            })
    return out


@app.get("/signals/by-politician")
def signals_by_politician(
    name: Optional[str] = None,
    days: int = Query(60, ge=1, le=365),
    limit: int = Query(50, ge=1, le=500),
) -> list[dict]:
    """Politician trades filtered by partial name match (case-insensitive)
    and optional date window. Returns chamber, weight, source URL via meta."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    needle = (name or "").strip().lower()
    with SessionLocal() as s:
        rows = s.scalars(
            select(Signal)
            .where(Signal.kind == "politician")
            .where(Signal.as_of >= cutoff)
            .order_by(desc(Signal.as_of))
            .limit(limit * 5)  # over-fetch so the post-filter still hits limit
        ).all()
    out = []
    for r in rows:
        meta = r.meta or {}
        pol = (meta.get("politician") or r.source or "").strip()
        if needle and needle not in pol.lower():
            continue
        out.append({
            "id": r.id,
            "ticker": r.ticker,
            "politician": pol,
            "chamber": meta.get("chamber"),
            "direction": r.direction,
            "amount": r.amount,
            "as_of": _iso_utc(r.as_of),
            "source_url": meta.get("source_url"),
        })
        if len(out) >= limit:
            break
    return out


@app.get("/signals")
def signals(limit: int = Query(100, ge=1, le=500), kind: Optional[str] = None) -> list[dict]:
    with SessionLocal() as s:
        q = select(Signal).order_by(desc(Signal.as_of)).limit(limit)
        if kind:
            q = select(Signal).where(Signal.kind == kind).order_by(desc(Signal.as_of)).limit(limit)
        rows = s.scalars(q).all()
    return [
        {
            "id": sig.id,
            "ticker": sig.ticker,
            "kind": sig.kind,
            "source": sig.source,
            "direction": sig.direction,
            "amount": sig.amount,
            "as_of": _iso_utc(sig.as_of),
            "meta": sig.meta or {},
        }
        for sig in rows
    ]


@app.get("/tape")
def tape(limit: int = 16) -> list[dict]:
    """Scrolling-ticker feed: top universe names with current mid + 20-day return."""
    from bot.config import FULL_UNIVERSE
    featured = [
        "SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "GOOGL",
        "META", "AMD", "JPM", "BAC", "XOM", "UNH", "AGG", "TLT",
    ][:limit]
    out = []
    with SessionLocal() as s:
        for t in featured:
            closes = s.execute(
                select(PriceHistory.close)
                .where(PriceHistory.ticker == t)
                .order_by(desc(PriceHistory.trade_date))
                .limit(21)
            ).all()
            if not closes:
                continue
            last = closes[0][0]
            baseline = closes[-1][0] if len(closes) > 1 else last
            chg = (last / baseline) - 1 if baseline else 0
            out.append({"s": t, "p": last, "c": chg})
    # If no price history yet, return an empty list rather than fabricate data.
    return out


# ---------------------------------------------------------------------------
# Company dossier + market recap (dashboard v2 — holdings detail & Closing Bell)
# ---------------------------------------------------------------------------

@app.get("/company/{ticker}")
def company(ticker: str) -> dict:
    """Company profile for the holdings dossier — read-through cache over
    yfinance with a 30-day TTL (bot.company). Serves a stale row rather than
    erroring when yfinance is unreachable; 404 only when we have nothing."""
    try:
        prof = get_profile(ticker)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if prof is None:
        raise HTTPException(404, f"no profile available for {ticker.upper().strip()}")
    return prof


_ANALYST_RX = re.compile(
    r"upgrade|downgrade|price target|analyst|initiat\w+ coverage|overweight"
    r"|underweight|outperform|underperform|reiterat|raises target|cuts target"
    r"|buy rating|sell rating|hold rating|top pick|street",
    re.IGNORECASE,
)


@app.get("/market/recap")
def market_recap() -> dict:
    """Daily market wrap for the dashboard's Closing Bell: index moves, VIX +
    regime, top movers across the tracked universe, analyst-flavored
    headlines, and the close routine's narrative. Everything is served from
    local tables — no Alpaca or network calls on this path."""
    from bot.config import EQUITY_UNIVERSE

    with SessionLocal() as s:
        spy_dates = s.execute(
            select(PriceHistory.trade_date)
            .where(PriceHistory.ticker == "SPY")
            .order_by(desc(PriceHistory.trade_date))
            .limit(2)
        ).all()
        if len(spy_dates) < 2:
            raise HTTPException(404, "not enough price history for a recap yet")
        d_last, d_prev = spy_dates[0][0], spy_dates[1][0]
        price_rows = s.execute(
            select(PriceHistory.ticker, PriceHistory.trade_date, PriceHistory.close)
            .where(PriceHistory.trade_date.in_([d_last, d_prev]))
        ).all()
        held = {p.ticker for p in s.scalars(select(Position)).all()}
        regime = s.scalars(
            select(MarketRegime).order_by(desc(MarketRegime.as_of)).limit(1)
        ).first()
        close_run = s.scalars(
            select(LLMRun)
            .where(LLMRun.routine == "close")
            .order_by(desc(LLMRun.started_at))
            .limit(1)
        ).first()
        news_cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
        news_rows = s.scalars(
            select(NewsItem)
            .where(NewsItem.published_at >= news_cutoff.replace(tzinfo=None))
            .order_by(desc(NewsItem.published_at))
            .limit(400)
        ).all()

    last: dict[str, float] = {}
    prev: dict[str, float] = {}
    for t, td, c in price_rows:
        (last if td == d_last else prev)[t] = c

    def _mover(t: str) -> dict | None:
        if t not in last or not prev.get(t):
            return None
        return {
            "ticker": t,
            "close": last[t],
            "pct_1d": (last[t] / prev[t]) - 1,
            "held": t in held,
        }

    indexes = [m for m in (_mover(t) for t in ("SPY", "QQQ")) if m]
    movers = [m for m in (_mover(t) for t in EQUITY_UNIVERSE) if m]
    movers.sort(key=lambda m: m["pct_1d"], reverse=True)
    gainers = movers[:6]
    losers = sorted(movers[-6:], key=lambda m: m["pct_1d"])
    portfolio_movers = sorted(
        (m for m in movers if m["held"]),
        key=lambda m: abs(m["pct_1d"]),
        reverse=True,
    )

    analyst_buzz = []
    for r in news_rows:
        if not _ANALYST_RX.search(r.title or ""):
            continue
        analyst_buzz.append({
            "id": r.id,
            "title": r.title,
            "url": r.url,
            "source": r.source,
            "published_at": _iso_utc(r.published_at),
            "tickers": r.tickers or [],
            "vader_score": r.vader_score,
            "sentiment_label": _label_for(r.vader_score),
        })
        if len(analyst_buzz) >= 8:
            break

    return {
        "as_of": _iso_utc(d_last),
        "prev_date": _iso_utc(d_prev),
        "indexes": indexes,
        "vix": regime.vix if regime else None,
        "vix_5d_change": regime.vix_5d_change if regime else None,
        "breadth_pct": regime.breadth_pct if regime else None,
        "regime_label": regime.regime_label if regime else None,
        "gainers": gainers,
        "losers": losers,
        "portfolio_movers": portfolio_movers,
        "analyst_buzz": analyst_buzz,
        "close_note": (
            {
                "summary": close_run.summary or "",
                "started_at": _iso_utc(close_run.started_at),
                "status": close_run.status,
            }
            if close_run
            else None
        ),
    }


@app.get("/bot/status")
def bot_status() -> dict:
    """Recap for the BotRibbon. Surfaces the latest meaningful bot activity
    so the dashboard's "Running" indicator reflects what the bot is *actually*
    doing today, not the retired quant tick from days ago.

    Priority order for `last_tick_at`:
      1. Most recent successful LLM run (premarket / execute / midday / etc.)
      2. Most recent JobRun of any kind (research_tick, regime, earnings, ...)
      3. Most recent legacy strategy_tick (preserved for back-compat)
    """
    with SessionLocal() as s:
        last_llm = s.scalars(
            select(LLMRun).order_by(desc(LLMRun.started_at)).limit(1)
        ).first()
        last_job = s.scalars(
            select(JobRun).order_by(desc(JobRun.started_at)).limit(1)
        ).first()
        last_decision = s.scalars(
            select(Decision).order_by(desc(Decision.at)).limit(1)
        ).first()
        from api.terminal import _stop_protection  # late: terminal imports this module's app

        protection = _stop_protection(s, datetime.now(timezone.utc))

    # Pick the most recent activity across LLM runs and any job_run.
    candidates: list[tuple[datetime, str, str]] = []
    if last_llm and last_llm.started_at:
        candidates.append((
            last_llm.started_at,
            last_llm.status,
            f"llm_{last_llm.routine}",
        ))
    if last_job and last_job.started_at:
        candidates.append((
            last_job.started_at,
            last_job.status,
            last_job.job_name,
        ))
    candidates.sort(key=lambda c: c[0], reverse=True)

    if candidates:
        ts, status, kind = candidates[0]
        last_tick_at = _iso_utc(ts)
        last_tick_status = status
        last_tick_kind = kind
    else:
        last_tick_at = None
        last_tick_status = None
        last_tick_kind = None

    # One answer to "is the automation running?" for every dashboard surface:
    # routines must be enabled and the newest LLM routine younger than ~3.5
    # days (a weekend + holiday). Mirrors api.terminal.BOT_STALE.
    stale = last_llm is None or (
        datetime.now(timezone.utc) - (last_llm.started_at if last_llm.started_at.tzinfo else last_llm.started_at.replace(tzinfo=timezone.utc))
    ) > timedelta(hours=84)
    return {
        "routines_enabled": bool(settings.llm_routines_enabled),
        "stale": stale,
        "active": bool(settings.llm_routines_enabled) and not stale,
        # Trailing stops without a broker order are sold by the 5-min
        # sync_account job, which runs even with routines disabled — but only
        # while the scheduler is alive and DRY_RUN is off.
        "scheduler_alive": protection["scheduler_alive"],
        "synthetic_stops": protection["synthetic_stops"],
        "dry_run": protection["dry_run"],
        "last_sync_at": protection["last_sync_at"],
        "last_tick_at": last_tick_at,
        "last_tick_status": last_tick_status,
        "last_tick_kind": last_tick_kind,
        "interval_seconds": 900,  # research_tick cadence; LLM routines anchored to ET clock
        "last_llm_run": (
            {
                "id": last_llm.id,
                "routine": last_llm.routine,
                "started_at": _iso_utc(last_llm.started_at),
                "status": last_llm.status,
                "tool_calls": last_llm.tool_calls,
                "usd_cost": last_llm.usd_cost,
            }
            if last_llm
            else None
        ),
        "last_decision": (
            {
                "at": _iso_utc(last_decision.at),
                "ticker": last_decision.ticker,
                "action": last_decision.action,
                "composite_score": last_decision.composite_score,
                "reason": last_decision.reason,
            }
            if last_decision
            else None
        ),
    }


@app.get("/jobs")
def jobs(limit: int = 30) -> list[dict]:
    with SessionLocal() as s:
        rows = s.scalars(
            select(JobRun).order_by(desc(JobRun.started_at)).limit(limit)
        ).all()
    return [
        {
            "id": j.id,
            "job_name": j.job_name,
            "started_at": _iso_utc(j.started_at),
            "finished_at": _iso_utc(j.finished_at),
            "status": j.status,
            "message": j.message,
        }
        for j in rows
    ]


# ---------------------------------------------------------------------------
# LLM-era endpoints (Phase 4)
# ---------------------------------------------------------------------------


@app.get("/llm/runs")
def llm_runs(limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    """Recent LLMRun rows for the dashboard's routine-history panel.

    Each row includes token breakdown and tool_trace so the UI can render a
    "what did the model do" bullet list without replaying the conversation.
    """
    with SessionLocal() as s:
        rows = s.scalars(
            select(LLMRun).order_by(desc(LLMRun.started_at)).limit(limit)
        ).all()
    return [
        {
            "id": r.id,
            "routine": r.routine,
            "started_at": _iso_utc(r.started_at),
            "finished_at": _iso_utc(r.finished_at),
            "status": r.status,
            "model": r.model,
            "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens,
            "cache_read_tokens": r.cache_read_tokens,
            "cache_write_tokens": r.cache_write_tokens,
            "usd_cost": round(r.usd_cost, 4),
            "web_search_calls": r.web_search_calls,
            "tool_calls": r.tool_calls,
            "tool_trace": r.tool_trace or [],
            "summary": r.summary or "",
            "error": r.error,
        }
        for r in rows
    ]


@app.get("/llm/cost")
def llm_cost() -> dict:
    """Today (UTC) + this week spend + budget so the UI can render a bar."""
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # "week" = rolling 7-day window; simpler than ISO-week math and enough
    # for the dashboard card.
    week_start = today_start - timedelta(days=7)
    with SessionLocal() as s:
        today = s.scalars(
            select(LLMRun.usd_cost).where(LLMRun.started_at >= today_start)
        ).all()
        week = s.scalars(
            select(LLMRun.usd_cost).where(LLMRun.started_at >= week_start)
        ).all()
        cache_read = s.scalars(
            select(LLMRun.cache_read_tokens).where(LLMRun.started_at >= today_start)
        ).all()
        cache_write = s.scalars(
            select(LLMRun.cache_write_tokens).where(LLMRun.started_at >= today_start)
        ).all()
    today_usd = float(sum(today))
    week_usd = float(sum(week))
    budget = settings.llm_daily_usd_budget
    cr_total = int(sum(cache_read))
    cw_total = int(sum(cache_write))
    cache_hit_ratio = (
        cr_total / (cr_total + cw_total) if (cr_total + cw_total) else None
    )
    return {
        "today_usd": round(today_usd, 4),
        "week_usd": round(week_usd, 4),
        "budget_usd": float(budget),
        "remaining_usd": round(max(0.0, budget - today_usd), 4),
        "cache_hit_ratio": (
            round(cache_hit_ratio, 3) if cache_hit_ratio is not None else None
        ),
    }


_MEMORY_NAMES = ("strategy", "portfolio", "trade_log", "research_log")


@app.get("/memory/{name}")
def memory_file(name: str) -> dict:
    """Return a memory file's raw markdown + metadata. Whitelisted names
    only — anything else is a 404."""
    if name not in _MEMORY_NAMES:
        raise HTTPException(404, f"memory file {name!r} not found")
    return {
        "name": name,
        "content": llm_memory.read(name),  # type: ignore[arg-type]
        **llm_memory.stat(name),            # type: ignore[arg-type]
    }


@app.get("/routines/next")
def routines_next() -> dict:
    """Next-firing time for each routine + which one is next up. The
    schedule itself lives in ``bot.schedule`` (America/New_York cron
    tuples, shared with the chat agent's status tool)."""
    now = datetime.now(timezone.utc)
    entries = schedule_mod.next_routines(now)
    return {
        "now_utc": _iso_utc(now),
        "routines_enabled": settings.llm_routines_enabled,
        "next": entries[0],
        "all": entries,
    }


# ---------------------------------------------------------------------------
# Manual trade endpoint — the dashboard's user-driven escape hatch.
# ---------------------------------------------------------------------------


class ManualTradeRequest(BaseModel):
    """Body for ``POST /trade/manual``.

    Provide exactly one of ``qty`` or ``notional_usd``. The endpoint computes
    the missing one from a live mid quote.
    """

    symbol: str = Field(..., min_length=1, max_length=16)
    side: str = Field(..., pattern="^(buy|sell)$")
    qty: Optional[float] = Field(None, gt=0)
    notional_usd: Optional[float] = Field(None, gt=0)
    note: str = Field("", max_length=200)
    # Paper Alpaca will queue an order placed after-hours; require an
    # explicit opt-in so a misclick at 2 AM doesn't get filled at the open.
    allow_after_hours: bool = False


@app.post("/trade/manual")
def trade_manual(req: ManualTradeRequest) -> dict:
    """Execute a manual buy or sell from the dashboard.

    Hits Alpaca via :func:`bot.manual_trade.manual_trade`, which:
      * pre-cancels any opposite-side open orders on the symbol,
      * honors ``DRY_RUN`` (returns a ``DRY-MAN-…`` order id, no Alpaca call),
      * persists ``Trade`` + ``Decision`` rows tagged ``manual_{side}``,
      * appends a ``MANUAL`` line to ``memory/trade_log.md``.

    Returns the placed trade so the UI can flash a confirmation immediately
    without waiting for the next ``/trades`` poll.
    """
    try:
        return manual_trade(
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            notional_usd=req.notional_usd,
            note=req.note,
            allow_after_hours=req.allow_after_hours,
        )
    except ManualTradeError as exc:
        # 400 — user can fix their input and resubmit.
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # pragma: no cover — surface for the dashboard
        # 500 — log + surface a short message; full traceback goes to api.log.
        from loguru import logger as _logger
        _logger.exception("manual_trade failed: {}", exc)
        raise HTTPException(status_code=500, detail=f"internal error: {exc}")


# ---------------------------------------------------------------------------
# The Desk — dashboard chat agent on local Ollama, streamed over SSE.
# ---------------------------------------------------------------------------
# Sessions are in-process (the drawer keeps its own transcript); the agent
# runs in a worker thread and hands events to the async generator through
# an asyncio.Queue. A client disconnect flips the cancel flag so the Ollama
# stream is closed rather than left generating into the void.

_chat_sessions: dict[str, chat_agent.ChatSession] = {}
_CHAT_SESSION_CAP = 32
_SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def _chat_session(sid: str | None, model: str | None) -> chat_agent.ChatSession:
    s = _chat_sessions.get(sid or "")
    if s is None or (model and s.model != model):
        s = chat_agent.ChatSession(model=model or settings.chat_model)
        _chat_sessions[s.id] = s
        while len(_chat_sessions) > _CHAT_SESSION_CAP:
            oldest = min(_chat_sessions.values(), key=lambda x: x.last_used)
            _chat_sessions.pop(oldest.id, None)
    s.last_used = time.time()
    return s


def _sse(ev: dict) -> str:
    return f"data: {json.dumps(ev, default=str)}\n\n"


async def _chat_stream(request: Request, session: chat_agent.ChatSession, work) -> "AsyncIterator[str]":
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    cancel = threading.Event()

    def emit(ev: dict | None) -> None:
        loop.call_soon_threadsafe(q.put_nowait, ev)

    def runner() -> None:
        try:
            work(emit, cancel)
        except Exception as exc:
            from loguru import logger as _logger
            _logger.exception("desk chat crashed: {}", exc)
            emit({"t": "error", "message": f"{exc.__class__.__name__}: {exc}"})
        finally:
            session.lock.release()
            emit({"t": "done"})
            emit(None)

    threading.Thread(target=runner, daemon=True, name="desk-chat").start()
    yield _sse({"t": "sid", "sid": session.id, "model": session.model})
    while True:
        try:
            ev = await asyncio.wait_for(q.get(), timeout=1.0)
        except asyncio.TimeoutError:
            if await request.is_disconnected():
                cancel.set()
                return
            yield ": ping\n\n"
            continue
        if ev is None:
            return
        yield _sse(ev)


class ChatRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=8000)
    sid: Optional[str] = None
    model: Optional[str] = None


class ChatConfirmRequest(BaseModel):
    sid: str
    id: str
    approved: bool


@app.get("/chat/status")
def chat_status() -> dict:
    models = ollama_client.list_models()
    names = [m["name"] for m in models]
    default = settings.chat_model if settings.chat_model in names else (names[0] if names else None)
    # If another local app has our model resident at a different context
    # size, Ollama reloads it on the first Desk turn (~20 s). Surface that.
    resident = next((m for m in ollama_client.loaded() if m["name"] == default), None) if default else None
    return {
        "ok": bool(models),
        "url": settings.ollama_url,
        "models": models,
        "default": default,
        "num_ctx": settings.chat_num_ctx,
        "loaded_context": resident["context_length"] if resident else None,
        "hint": None if models else f"Ollama is not reachable at {settings.ollama_url} — run `ollama serve`",
    }


def _acquire(session: chat_agent.ChatSession) -> None:
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "the Desk is still answering — press Stop first")


@app.post("/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    if not ollama_client.list_models():
        raise HTTPException(503, f"Ollama is not reachable at {settings.ollama_url} — run `ollama serve`")
    session = _chat_session(req.sid, req.model)
    _acquire(session)
    chat_agent.abandon_pending(session)  # a new message supersedes an unconfirmed card
    session.messages.append({"role": "user", "content": req.text.strip()})
    return StreamingResponse(
        _chat_stream(request, session, lambda emit, cancel: chat_agent.run(session, emit, cancel)),
        media_type="text/event-stream", headers=_SSE_HEADERS,
    )


@app.post("/chat/confirm")
async def chat_confirm(req: ChatConfirmRequest, request: Request) -> StreamingResponse:
    session = _chat_sessions.get(req.sid)
    if session is None or session.pending is None or session.pending.call["id"] != req.id:
        raise HTTPException(409, "that action is no longer pending")
    _acquire(session)
    session.last_used = time.time()
    return StreamingResponse(
        _chat_stream(request, session, lambda emit, cancel: chat_agent.resolve_pending(session, req.approved, emit, cancel)),
        media_type="text/event-stream", headers=_SSE_HEADERS,
    )


# ---------------------------------------------------------------------------
# Terminal read models (Bloomberg-style launchpad) — see api/terminal.py.
# ---------------------------------------------------------------------------
from api.terminal import router as _terminal_router  # noqa: E402
from api.agentic import router as _agent_router  # noqa: E402
from api.rules_api import router as _rules_router  # noqa: E402
from api.intel_api import router as _intel_router  # noqa: E402
from api.lab_api import router as _lab_router  # noqa: E402

app.include_router(_terminal_router)
app.include_router(_agent_router)
app.include_router(_rules_router)
app.include_router(_intel_router)
app.include_router(_lab_router)
