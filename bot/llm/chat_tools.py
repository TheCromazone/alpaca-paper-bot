"""Tool registry for the dashboard chat agent ("the Desk").

Same trust-boundary rule as ``bot/llm/tools.py``: the model proposes, the
handler verifies and executes. Read tools run immediately. Write tools
(``write=True``) are *described* first — ``describe(args)`` validates the
request and returns the text of a confirmation card — and only ``run`` once
the user approves in the drawer. Handlers raise ``ToolError`` for anything
the model should re-think; the message goes back to it verbatim.

Each entry:

    ChatTool(name, description, parameters, run(args, ctx), label(args),
             write=False, describe=None)

``ctx`` (``ChatContext``) lets handlers push UI events — a chart spec, a
page navigation — and flag ``changed`` so the drawer refreshes every panel
when the turn ends.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from loguru import logger
from sqlalchemy import String as SAString, cast, desc, func, select

from bot import control
from bot import schedule as schedule_mod
from bot.company import get_profile
from bot.config import (
    CHAT_FETCH_PAGE_MAX_CHARS,
    LLM_MAX_POSITION_PCT,
    LLM_RISK_APPETITE_PROFILES,
    LLM_TRAILING_STOP_MAX,
    LLM_TRAILING_STOP_MIN,
    SECTOR_MAP,
    settings,
)
from bot.db import (
    Decision,
    JobRun,
    LLMRun,
    NewsItem,
    PortfolioSnapshot,
    PriceHistory,
    SessionLocal,
    Signal,
    Trade,
    set_setting,
)
from bot.llm import memory
from bot.llm import tools as base
from bot.llm.tools import ToolError
from bot.manual_trade import ManualTradeError, manual_trade
from bot.performance import despike_equity, spy_bar_closes
from bot.risk import RISK_APPETITE_KEY, appetite_profile
from bot.signals import regime as regime_mod


# ---------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------


@dataclass
class ChatContext:
    emit: Callable[[dict], None]
    changed: bool = False


@dataclass
class ChatTool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, ChatContext], Any]
    label: Callable[[dict], str]
    write: bool = False
    describe: Callable[[dict], str] | None = None

    @property
    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat(timespec="seconds")


def _int(args: dict, key: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(args.get(key, default))
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be an integer")
    return max(lo, min(hi, v))


def _ticker(args: dict, key: str = "ticker", required: bool = True) -> str | None:
    v = args.get(key)
    if v in (None, ""):
        if required:
            raise ToolError(f"{key} is required")
        return None
    v = str(v).upper().strip()
    if not re.match(r"^[A-Z][A-Z0-9.\-]{0,9}$", v):
        raise ToolError(f"{key} {v!r} is not a valid ticker")
    return v


def _reuse(name: str) -> Callable[[dict, ChatContext], Any]:
    """Adapt a ``bot/llm/tools.py`` handler (args-only) to the chat signature."""
    handler = base.REGISTRY[name].handler
    return lambda args, ctx: handler(args)


# ---------------------------------------------------------------------------
# Read tools
# ---------------------------------------------------------------------------


def _latest_theses(tickers: list[str]) -> dict[str, Decision]:
    if not tickers:
        return {}
    with SessionLocal() as s:
        rows = s.scalars(
            select(Decision)
            .where(Decision.ticker.in_(tickers))
            .where(Decision.action.in_(["buy", "manual_buy"]))
            .order_by(desc(Decision.at))
        ).all()
    out: dict[str, Decision] = {}
    for d in rows:
        out.setdefault(d.ticker, d)
    return out


def _h_bot_status(args: dict, ctx: ChatContext) -> dict:
    ap = appetite_profile()
    regime = regime_mod.latest() or {}
    with SessionLocal() as s:
        runs = s.scalars(select(LLMRun).order_by(desc(LLMRun.started_at)).limit(3)).all()
        jobs = s.scalars(select(JobRun).order_by(desc(JobRun.started_at)).limit(5)).all()
    nxt = schedule_mod.next_routines()
    routine_model = (
        settings.llm_model_codex if settings.llm_provider == "codex_oauth" else settings.llm_model
    )
    return {
        "now_utc": _iso(datetime.now(timezone.utc)),
        "dry_run": settings.dry_run,
        "routines_enabled": settings.llm_routines_enabled,
        "routine_provider": settings.llm_provider,
        "routine_model": routine_model,
        "appetite": {
            "level": ap["level"], "label": ap["label"],
            "max_position_pct": round(LLM_MAX_POSITION_PCT * ap["position_pct_mult"], 4),
            "max_new_per_day": ap["max_new_per_day"],
            "trailing_stop_pct": ap["trailing_stop_pct"],
            "midday_cut_pct": ap["midday_cut_pct"],
            "picks_max_pct": ap["picks_max_pct"],
        },
        "regime": regime.get("regime_label") or "unknown",
        "next_routine": nxt[0] if nxt else None,
        "schedule": [{"name": e["name"], "next_fire_utc": e["next_fire_utc"]} for e in nxt],
        "recent_llm_runs": [
            {
                "routine": r.routine, "status": r.status, "started_at": _iso(r.started_at),
                "tool_calls": r.tool_calls, "error": r.error,
                "summary": (r.summary or "")[:400],
            }
            for r in runs
        ],
        "recent_jobs": [
            {"job": j.job_name, "status": j.status, "started_at": _iso(j.started_at),
             "message": (j.message or "")[:160]}
            for j in jobs
        ],
    }


def _h_portfolio(args: dict, ctx: ChatContext) -> dict:
    snap = base._portfolio_snapshot()
    theses = _latest_theses([p["ticker"] for p in snap["positions"]])
    positions = []
    for p in sorted(snap["positions"], key=lambda x: -x["market_value"]):
        d = theses.get(p["ticker"])
        avg = p["avg_cost"] or 0
        positions.append({
            **p,
            "sector": SECTOR_MAP.get(p["ticker"], "Other"),
            "unrealized_pct": round((p["market_price"] / avg - 1), 4) if avg else None,
            "weight": round(p["market_value"] / snap["equity"], 4) if snap["equity"] else None,
            "thesis": (d.reason or "")[:400] if d else None,
            "thesis_at": _iso(d.at) if d else None,
        })
    eq = snap["equity"] or 0
    return {
        "equity": snap["equity"],
        "cash": snap["cash"],
        "cash_pct": round(snap["cash"] / eq, 4) if eq else None,
        "buying_power": snap["buying_power"],
        "invested": snap["equity"] - snap["cash"],
        "invested_pct": round((snap["equity"] - snap["cash"]) / eq, 4) if eq else None,
        "position_count": len(positions),
        "positions": positions,
    }


# Live "what is the market doing" — index, haven and sector ETFs straight from
# Alpaca (IEX feed), not the nightly regime job. Cached 10 min per process.
_SNAPSHOT_GROUPS = {
    "index": ["SPY", "QQQ", "DIA", "IWM"],
    "havens": ["TLT", "GLD"],
    "sector": ["XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLRE", "XLU"],
}
_snapshot_cache: dict[str, Any] = {"at": 0.0, "data": None}


def _pct(last: float | None, base: float | None) -> float | None:
    return round(last / base - 1, 4) if last and base else None


def _h_market_snapshot(args: dict, ctx: ChatContext) -> dict:
    import time as _time
    from zoneinfo import ZoneInfo

    if _snapshot_cache["data"] and _time.time() - _snapshot_cache["at"] < 600:
        return _snapshot_cache["data"]
    c = base._alpaca()
    syms = [s for g in _SNAPSHOT_GROUPS.values() for s in g]
    try:
        quotes = c.latest_quotes(syms)
    except Exception as exc:
        raise ToolError(f"quote feed failed: {exc.__class__.__name__}: {str(exc)[:120]}")
    today_et = datetime.now(ZoneInfo("America/New_York")).date()
    rows = []
    for group, group_syms in _SNAPSHOT_GROUPS.items():
        for s in group_syms:
            bars = c.daily_closes(s, limit=25)
            closes = [cl for _, cl in bars]
            # Today's partial bar (if present) is not a reference close.
            if bars and bars[-1][0].astimezone(ZoneInfo("America/New_York")).date() == today_et:
                closes = closes[:-1]
            last = quotes.get(s) or (bars[-1][1] if bars else None)
            ref = lambda n: closes[-n] if len(closes) >= n else None  # noqa: E731
            rows.append({
                "symbol": s, "group": group, "last": round(last, 2) if last else None,
                "chg_1d": _pct(last, ref(1)), "chg_5d": _pct(last, ref(5)), "chg_20d": _pct(last, ref(20)),
            })
    sectors = [r for r in rows if r["group"] == "sector"]
    up = sum(1 for r in sectors if (r["chg_1d"] or 0) > 0)
    try:
        market_open = c.market_is_open()
    except Exception:
        market_open = None
    regime = regime_mod.latest() or {}
    data = {
        "as_of": _iso(datetime.now(timezone.utc)), "market_open": market_open,
        "regime": regime.get("regime_label") or "unknown",
        "sector_breadth_1d": f"{up} of {len(sectors)} sectors up",
        "index": [r for r in rows if r["group"] == "index"],
        "havens": [r for r in rows if r["group"] == "havens"],
        "sectors_best_to_worst_1d": sorted(sectors, key=lambda r: -(r["chg_1d"] or 0)),
    }
    _snapshot_cache.update(at=_time.time(), data=data)
    return data


def _h_recent_trades(args: dict, ctx: ChatContext) -> dict:
    limit = _int(args, "limit", 15, 1, 100)
    days = _int(args, "days", 30, 1, 365)
    ticker = _ticker(args, required=False)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        q = select(Trade).where(Trade.submitted_at >= cutoff)
        if ticker:
            q = q.where(Trade.ticker == ticker)
        rows = s.scalars(q.order_by(desc(Trade.submitted_at)).limit(limit)).all()
        out = []
        for t in rows:
            d = next(iter(t.decisions), None)
            out.append({
                "at": _iso(t.submitted_at), "ticker": t.ticker, "side": t.side,
                "qty": t.qty, "price": t.price, "notional": round(t.notional, 2),
                "status": t.status, "dry_run": t.dry_run,
                "action": d.action if d else None,
                "reason": (d.reason or "")[:300] if d else None,
            })
    return {"trades": out}


def _h_llm_runs(args: dict, ctx: ChatContext) -> dict:
    limit = _int(args, "limit", 5, 1, 30)
    routine = args.get("routine")
    with SessionLocal() as s:
        q = select(LLMRun).order_by(desc(LLMRun.started_at))
        if routine:
            q = q.where(LLMRun.routine == str(routine))
        rows = s.scalars(q.limit(limit)).all()
    return {
        "runs": [
            {
                "id": r.id, "routine": r.routine, "status": r.status,
                "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at),
                "model": r.model, "tool_calls": r.tool_calls,
                "tools_used": [t.get("name") for t in (r.tool_trace or [])],
                "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                "summary": (r.summary or "")[:1500], "error": r.error,
            }
            for r in rows
        ]
    }


def _h_recent_news(args: dict, ctx: ChatContext) -> dict:
    ticker = _ticker(args, required=False)
    days = _int(args, "days", 3, 1, 30)
    limit = _int(args, "limit", 10, 1, 25)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        q = select(NewsItem).where(NewsItem.published_at >= cutoff).order_by(desc(NewsItem.published_at))
        if ticker:
            q = q.where(cast(NewsItem.tickers, SAString).like(f'%"{ticker}"%'))
        rows = s.scalars(q.limit(limit * 2)).all()
    out = []
    for r in rows:
        if ticker and ticker not in (r.tickers or []):
            continue
        out.append({
            "title": r.title, "source": r.source, "url": r.url,
            "published_at": _iso(r.published_at), "tickers": r.tickers or [],
            "vader_score": r.vader_score, "finbert_label": r.finbert_label,
            "summary": (r.summary or "")[:240],
        })
        if len(out) >= limit:
            break
    return {"items": out}


def _h_signals(args: dict, ctx: ChatContext) -> dict:
    kind = args.get("kind", "all")
    ticker = _ticker(args, required=False)
    days = _int(args, "days", 30, 1, 180)
    limit = _int(args, "limit", 20, 1, 40)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        q = select(Signal).where(Signal.as_of >= cutoff)
        if kind in ("politician", "investor"):
            q = q.where(Signal.kind == kind)
        if ticker:
            q = q.where(func.upper(Signal.ticker) == ticker)
        rows = s.scalars(q.order_by(desc(Signal.as_of)).limit(limit)).all()
    return {
        "signals": [
            {
                "ticker": r.ticker, "kind": r.kind, "source": r.source,
                "who": (r.meta or {}).get("politician") or (r.meta or {}).get("fund") or r.source,
                "chamber": (r.meta or {}).get("chamber"),
                "direction": r.direction, "amount": r.amount, "as_of": _iso(r.as_of),
            }
            for r in rows
        ]
    }


def _equity_daily(days: int) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        rows = s.scalars(
            select(PortfolioSnapshot)
            .where(PortfolioSnapshot.at >= since)
            .order_by(PortfolioSnapshot.at)
        ).all()
        bars = spy_bar_closes(s)
    by_day: dict[str, dict] = {}
    for r in despike_equity(rows):
        if r.spy_close is None:
            continue
        by_day[r.at.date().isoformat()] = {
            "date": r.at.date().isoformat(), "equity": r.equity,
            "spy_close": bars.get(r.at.date(), r.spy_close),
        }
    return list(by_day.values())


def _h_equity_history(args: dict, ctx: ChatContext) -> dict:
    days = _int(args, "days", 30, 2, 365)
    pts = _equity_daily(days)
    if len(pts) < 2:
        return {"days": days, "points": pts, "note": "not enough snapshots yet"}
    f, l = pts[0], pts[-1]
    return {
        "days": days,
        "bot_return_pct": round(l["equity"] / f["equity"] - 1, 4),
        "spy_return_pct": round(l["spy_close"] / f["spy_close"] - 1, 4),
        "start_equity": f["equity"], "end_equity": l["equity"],
        "points": pts,
    }


def _price_daily(ticker: str, days: int) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with SessionLocal() as s:
        rows = s.execute(
            select(PriceHistory.trade_date, PriceHistory.close)
            .where(PriceHistory.ticker == ticker)
            .where(PriceHistory.trade_date >= since)
            .order_by(PriceHistory.trade_date)
        ).all()
    return [{"date": d.date().isoformat(), "close": c} for d, c in rows]


def _h_price_history(args: dict, ctx: ChatContext) -> dict:
    ticker = _ticker(args)
    days = _int(args, "days", 60, 2, 365)
    pts = _price_daily(ticker, days)
    if not pts:
        return {"ticker": ticker, "points": [], "note": "no price history for this ticker (universe only)"}
    return {
        "ticker": ticker, "days": days,
        "return_pct": round(pts[-1]["close"] / pts[0]["close"] - 1, 4) if pts[0]["close"] else None,
        "points": pts,
    }


def _h_job_runs(args: dict, ctx: ChatContext) -> dict:
    limit = _int(args, "limit", 10, 1, 50)
    with SessionLocal() as s:
        rows = s.scalars(select(JobRun).order_by(desc(JobRun.started_at)).limit(limit)).all()
    return {
        "jobs": [
            {"job": j.job_name, "status": j.status, "started_at": _iso(j.started_at),
             "finished_at": _iso(j.finished_at), "message": (j.message or "")[:200]}
            for j in rows
        ]
    }


def _h_company(args: dict, ctx: ChatContext) -> dict:
    ticker = _ticker(args)
    try:
        prof = get_profile(ticker)
    except ValueError as exc:
        raise ToolError(str(exc))
    if not prof:
        raise ToolError(f"no company profile available for {ticker}")
    if prof.get("description"):
        prof["description"] = prof["description"][:1200]
    return prof


def _h_fetch_page(args: dict, ctx: ChatContext) -> dict:
    url = str(args.get("url") or "").strip()
    if not re.match(r"^https?://", url):
        raise ToolError("url must start with http:// or https://")
    import requests
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        r.raise_for_status()
    except Exception as exc:
        raise ToolError(f"fetch failed: {exc.__class__.__name__}: {str(exc)[:120]}")
    text = None
    try:
        import trafilatura
        text = trafilatura.extract(r.text, include_comments=False, include_tables=True)
    except Exception:
        text = None
    if not text:
        text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", r.text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
    return {"url": url, "chars": len(text), "text": text[:CHAT_FETCH_PAGE_MAX_CHARS]}


# ---------------------------------------------------------------------------
# UI tools — chart + navigation
# ---------------------------------------------------------------------------

_CHART_KINDS = ("equity_vs_spy", "ticker_price", "positions_pnl", "sector_weights", "custom")
_PAGES = ("/", "/positions", "/trades", "/news", "/signals")


def _digest(series: list[dict]) -> list[dict]:
    out = []
    for s in series:
        ys = [p["y"] for p in s["points"] if isinstance(p.get("y"), (int, float))]
        out.append({
            "name": s["name"], "n": len(ys),
            "first": ys[0] if ys else None, "last": ys[-1] if ys else None,
            "min": min(ys) if ys else None, "max": max(ys) if ys else None,
        })
    return out


def _h_show_chart(args: dict, ctx: ChatContext) -> dict:
    kind = str(args.get("kind") or "")
    if kind not in _CHART_KINDS:
        raise ToolError(f"kind must be one of {list(_CHART_KINDS)}")
    title = str(args.get("title") or "")
    spec: dict[str, Any]
    if kind == "equity_vs_spy":
        days = _int(args, "days", 30, 2, 365)
        pts = _equity_daily(days)
        if len(pts) < 2:
            raise ToolError("not enough equity snapshots to chart yet")
        e0, s0 = pts[0]["equity"], pts[0]["spy_close"]
        pr, sr = pts[-1]["equity"] / e0 - 1, pts[-1]["spy_close"] / s0 - 1
        spec = {
            "type": "line", "y_format": "pct",
            "title": title or f"Portfolio vs S&P 500 — last {days} days",
            "series": [
                {"name": "Portfolio", "points": [{"x": p["date"], "y": round(p["equity"] / e0 - 1, 4)} for p in pts]},
                {"name": "SPY", "points": [{"x": p["date"], "y": round(p["spy_close"] / s0 - 1, 4)} for p in pts]},
            ],
            # One plain sentence so the model reports the verdict, not the min/max.
            "summary": (
                f"Portfolio {pr:+.2%} vs SPY {sr:+.2%} over {days} days — "
                f"{'ahead' if pr > sr else 'behind'} by {abs(pr - sr) * 100:.2f} pts"
            ),
        }
    elif kind == "ticker_price":
        ticker = _ticker(args)
        days = _int(args, "days", 60, 2, 365)
        pts = _price_daily(ticker, days)
        if len(pts) < 2:
            raise ToolError(f"no daily closes stored for {ticker} — only universe tickers are tracked")
        spec = {
            "type": "line", "y_format": "usd",
            "title": title or f"{ticker} close — last {days} days",
            "series": [{"name": ticker, "points": [{"x": p["date"], "y": p["close"]} for p in pts]}],
        }
    elif kind == "positions_pnl":
        book = _h_portfolio({}, ctx)
        rows = sorted(book["positions"], key=lambda p: p["unrealized_pct"] or 0)
        if not rows:
            raise ToolError("no open positions to chart")
        spec = {
            "type": "bar", "y_format": "pct",
            "title": title or "Unrealized P/L by position",
            "series": [{"name": "Unrealized %", "points": [{"x": p["ticker"], "y": p["unrealized_pct"] or 0} for p in rows]}],
        }
    elif kind == "sector_weights":
        book = _h_portfolio({}, ctx)
        weights: dict[str, float] = {}
        for p in book["positions"]:
            weights[p["sector"]] = weights.get(p["sector"], 0.0) + (p["weight"] or 0)
        if not weights:
            raise ToolError("no open positions to chart")
        spec = {
            "type": "bar", "y_format": "pct",
            "title": title or "Sector weights (% of equity)",
            "series": [{"name": "Weight", "points": [
                {"x": k, "y": round(v, 4)} for k, v in sorted(weights.items(), key=lambda kv: -kv[1])
            ]}],
        }
    else:  # custom
        series = args.get("series")
        if not isinstance(series, list) or not series or len(series) > 6:
            raise ToolError("custom charts need 1–6 series: [{name, points: [{x, y}]}]")
        clean = []
        for s in series:
            pts = s.get("points") if isinstance(s, dict) else None
            if not isinstance(pts, list) or not pts or len(pts) > 500:
                raise ToolError("each series needs 1–500 points of {x, y}")
            cp = []
            for p in pts:
                try:
                    cp.append({"x": str(p["x"]), "y": float(p["y"])})
                except (KeyError, TypeError, ValueError):
                    raise ToolError("every point needs an x label and a numeric y")
            clean.append({"name": str(s.get("name") or "series"), "points": cp})
        ctype = str(args.get("type") or "line")
        spec = {
            "type": ctype if ctype in ("line", "bar") else "line",
            "y_format": args.get("y_format") if args.get("y_format") in ("usd", "pct", "num") else "num",
            "title": title or "Chart",
            "series": clean,
        }
    summary = spec.pop("summary", None)
    ctx.emit({"t": "chart", "spec": spec})
    out = {"rendered": True, "title": spec["title"], "series": _digest(spec["series"])}
    if summary:
        out["summary"] = summary
    return out


def _h_open_page(args: dict, ctx: ChatContext) -> dict:
    path = str(args.get("path") or "/")
    if path not in _PAGES:
        raise ToolError(f"path must be one of {list(_PAGES)}")
    ctx.emit({"t": "navigate", "path": path})
    return {"ok": True, "path": path}


# ---------------------------------------------------------------------------
# Write tools — describe() validates and words the confirmation card; run()
# executes only after the user approves.
# ---------------------------------------------------------------------------


def _fmt_usd(v: float) -> str:
    return f"${v:,.2f}"


def _trade_args(args: dict) -> dict:
    symbol = _ticker(args, "symbol")
    side = str(args.get("side") or "").lower()
    if side not in ("buy", "sell"):
        raise ToolError("side must be 'buy' or 'sell'")
    qty = args.get("qty")
    notional = args.get("notional_usd")
    if (qty in (None, "", 0)) == (notional in (None, "", 0)):
        raise ToolError("provide exactly one of qty or notional_usd")
    try:
        qty = float(qty) if qty not in (None, "") else None
        notional = float(notional) if notional not in (None, "") else None
    except (TypeError, ValueError):
        raise ToolError("qty / notional_usd must be numbers")
    if (qty is not None and qty <= 0) or (notional is not None and notional <= 0):
        raise ToolError("size must be > 0")
    return {
        "symbol": symbol, "side": side, "qty": qty, "notional_usd": notional,
        "note": str(args.get("note") or "")[:200],
        # The confirmation card is the user's consent to queue after hours, so
        # default on; the model can still pass false to refuse a closed market.
        # (2026-09-14: the old default stalled every after-hours "make trades".)
        "allow_after_hours": bool(args.get("allow_after_hours", True)),
    }


def _order_lines(a: dict, c, snap: dict, quotes: dict | None = None) -> tuple[list[str], float | None]:
    """Card lines for one validated order + its estimated notional (None when no quote)."""
    held = {p["ticker"]: p for p in snap["positions"]}
    pos = held.get(a["symbol"])
    if a["side"] == "sell" and pos is None:
        raise ToolError(f"no position in {a['symbol']} — nothing to sell")
    mid = (quotes or {}).get(a["symbol"])
    if mid is None:
        try:
            mid = c.latest_quotes([a["symbol"]]).get(a["symbol"])
        except Exception:
            mid = None
    if not mid and pos:
        mid = pos["market_price"]
    if a["side"] == "sell" and a["qty"] is not None and a["qty"] > pos["qty"] + 1e-6:
        raise ToolError(f"you hold {pos['qty']} {a['symbol']}; cannot sell {a['qty']}")
    est_notional = a["notional_usd"] if a["notional_usd"] is not None else (a["qty"] * mid if mid else None)
    est_qty = a["qty"] if a["qty"] is not None else (a["notional_usd"] / mid if mid else None)
    lines = [f"{a['side'].upper()} {a['symbol']}"]
    if est_qty is not None and est_notional is not None:
        lines.append(f"≈ {est_qty:.4f} shares · {_fmt_usd(est_notional)} at ~{_fmt_usd(mid)}")
    elif a["notional_usd"] is not None:
        lines.append(f"{_fmt_usd(a['notional_usd'])} notional (no live quote yet)")
    else:
        lines.append(f"{a['qty']} shares (no live quote yet)")
    if pos:
        lines.append(f"Currently held: {pos['qty']} @ {_fmt_usd(pos['avg_cost'])}")
    if a["side"] == "buy" and est_notional is not None and snap["equity"]:
        cap = snap["equity"] * LLM_MAX_POSITION_PCT * appetite_profile()["position_pct_mult"]
        if est_notional > cap:
            lines.append(f"⚠ above the bot's per-buy cap ({_fmt_usd(cap)}) — manual override")
    if a["note"]:
        lines.append(f"Note: {a['note']}")
    return lines, est_notional


def _market_open(c) -> bool:
    try:
        return bool(c.market_is_open())
    except Exception:
        return True


def _closing_lines(market_open: bool) -> list[str]:
    out = []
    if not market_open:
        out.append("Market is closed — Alpaca paper queues this for the next open.")
    out.append("DRY_RUN is on: recorded, not sent to Alpaca." if settings.dry_run
               else "Goes to the Alpaca paper account.")
    return out


def _d_place_trade(args: dict) -> str:
    a = _trade_args(args)
    c = base._alpaca()
    snap = base._portfolio_snapshot(c)
    market_open = _market_open(c)
    if not market_open and not a["allow_after_hours"]:
        raise ToolError("market is closed and allow_after_hours=false; drop that flag to queue it for the next open")
    lines, est = _order_lines(a, c, snap)
    if a["side"] == "buy" and est is not None and est > snap["buying_power"]:
        raise ToolError(f"buying power {_fmt_usd(snap['buying_power'])} < {_fmt_usd(est)}")
    return "\n".join(lines + _closing_lines(market_open))


def _r_place_trade(args: dict, ctx: ChatContext) -> dict:
    a = _trade_args(args)
    try:
        with control.acting_as("desk"):
            res = manual_trade(**a)
    except ManualTradeError as exc:
        raise ToolError(str(exc))
    ctx.changed = True
    return res


_MAX_BATCH_ORDERS = 12


def _batch_args(args: dict) -> list[dict]:
    orders = args.get("orders")
    if not isinstance(orders, list) or not orders:
        raise ToolError("orders must be a non-empty list of {symbol, side, qty | notional_usd, note}")
    if len(orders) > _MAX_BATCH_ORDERS:
        raise ToolError(f"max {_MAX_BATCH_ORDERS} orders per batch")
    allow = bool(args.get("allow_after_hours", True))
    out = []
    for i, o in enumerate(orders, 1):
        if not isinstance(o, dict):
            raise ToolError(f"order {i} must be an object")
        try:
            a = _trade_args({**o, "allow_after_hours": allow})
        except ToolError as exc:
            raise ToolError(f"order {i} ({o.get('symbol', '?')}): {exc}")
        out.append(a)
    seen = [f"{a['side']} {a['symbol']}" for a in out]
    if len(seen) != len(set(seen)):
        raise ToolError("duplicate symbol/side in the batch — merge them into one order")
    return out


def _d_place_trades(args: dict) -> str:
    orders = _batch_args(args)
    c = base._alpaca()
    snap = base._portfolio_snapshot(c)
    market_open = _market_open(c)
    if not market_open and not orders[0]["allow_after_hours"]:
        raise ToolError("market is closed and allow_after_hours=false; drop that flag to queue the orders for the next open")
    try:
        quotes = c.latest_quotes([a["symbol"] for a in orders])
    except Exception:
        quotes = {}
    blocks, buys, sells = [], 0.0, 0.0
    for i, a in enumerate(orders, 1):
        lines, est = _order_lines(a, c, snap, quotes)
        lines[0] = f"{i}. {lines[0]}"
        blocks.append("\n   ".join(lines))
        if est is not None:
            if a["side"] == "buy":
                buys += est
            else:
                sells += est
    if buys > snap["buying_power"] + sells:
        raise ToolError(f"total buys {_fmt_usd(buys)} exceed buying power {_fmt_usd(snap['buying_power'])} (+ sells {_fmt_usd(sells)})")
    eq, cash = snap["equity"] or 0.0, snap["cash"] or 0.0
    after = cash - buys + sells
    summary = [f"{len(orders)} orders: buy {_fmt_usd(buys)} · sell {_fmt_usd(sells)}"]
    if eq:
        summary.append(f"Cash {_fmt_usd(cash)} ({cash / eq:.0%}) → ≈ {_fmt_usd(after)} ({after / eq:.0%} of equity)")
    return "\n".join(blocks + [""] + summary + _closing_lines(market_open))


def _r_place_trades(args: dict, ctx: ChatContext) -> dict:
    orders = _batch_args(args)
    results, ok = [], 0
    for a in orders:
        try:
            with control.acting_as("desk"):
                res = manual_trade(**a)
            results.append({"symbol": a["symbol"], "side": a["side"], "ok": True,
                            "qty": res.get("qty"), "est_price": res.get("est_price"),
                            "status": res.get("status"), "order_id": res.get("order_id")})
            ok += 1
        except ManualTradeError as exc:
            results.append({"symbol": a["symbol"], "side": a["side"], "ok": False, "error": str(exc)})
        except Exception as exc:  # one bad order must not abort the rest of an approved plan
            logger.exception("desk batch order {} {} crashed: {}", a["side"], a["symbol"], exc)
            results.append({"symbol": a["symbol"], "side": a["side"], "ok": False, "error": repr(exc)[:200]})
    ctx.changed = True
    return {"submitted": ok, "failed": len(orders) - ok, "orders": results}


def _appetite_line(level: int) -> str:
    p = LLM_RISK_APPETITE_PROFILES[level]
    return (
        f"{p['label']} ({level:+d}): {LLM_MAX_POSITION_PCT * p['position_pct_mult']:.1%} per buy, "
        f"{p['max_new_per_day']} fresh name(s)/day, {p['trailing_stop_pct']:.0%} trail, "
        f"cut at -{p['midday_cut_pct']:.0%}, picks ≤ {p['picks_max_pct']:.0%} of equity"
    )


def _d_set_appetite(args: dict) -> str:
    try:
        level = int(args.get("level"))
    except (TypeError, ValueError):
        raise ToolError("level must be an integer from -2 (defensive) to +2 (aggressive)")
    if level not in LLM_RISK_APPETITE_PROFILES:
        raise ToolError("level must be between -2 and 2")
    cur = appetite_profile()["level"]
    if level == cur:
        raise ToolError(f"the dial is already at {LLM_RISK_APPETITE_PROFILES[cur]['label']} ({cur:+d})")
    return (
        f"Move the risk-appetite dial\nfrom {_appetite_line(cur)}\nto   {_appetite_line(level)}\n"
        "Applies to the next order the bot validates — no restart."
    )


def _r_set_appetite(args: dict, ctx: ChatContext) -> dict:
    level = int(args.get("level"))
    set_setting(RISK_APPETITE_KEY, str(level))
    ctx.changed = True
    return {"ok": True, "appetite": _appetite_line(level)}


def _d_set_trailing_stop(args: dict) -> str:
    symbol = _ticker(args, "symbol")
    try:
        trail = float(args.get("trail_percent"))
    except (TypeError, ValueError):
        raise ToolError("trail_percent must be a fraction like 0.07")
    if not (LLM_TRAILING_STOP_MIN <= trail <= LLM_TRAILING_STOP_MAX):
        raise ToolError(f"trail_percent must be within [{LLM_TRAILING_STOP_MIN}, {LLM_TRAILING_STOP_MAX}]")
    snap = base._portfolio_snapshot()
    pos = next((p for p in snap["positions"] if p["ticker"] == symbol), None)
    if pos is None:
        raise ToolError(f"no open position in {symbol}")
    return (
        f"Replace the trailing stop on {symbol} ({pos['qty']} sh @ ~{_fmt_usd(pos['market_price'])}) "
        f"with a {trail:.1%} trail.\nAny existing broker stop on {symbol} is cancelled first."
    )


def _r_set_trailing_stop(args: dict, ctx: ChatContext) -> dict:
    res = base._h_set_trailing_stop({"symbol": _ticker(args, "symbol"), "trail_percent": float(args["trail_percent"])})
    ctx.changed = True
    return res


def _d_cancel_order(args: dict) -> str:
    oid = str(args.get("order_id") or "").strip()
    if not oid:
        raise ToolError("order_id is required — call list_open_orders first")
    orders = base._alpaca().open_orders()
    o = next((o for o in orders if str(o.get("id")) == oid), None)
    if o is None:
        raise ToolError(f"no open order with id {oid}")
    return f"Cancel open {str(o.get('side', '')).upper()} {o.get('qty') or o.get('notional')} {o.get('symbol')} ({o.get('type')}) — id {oid}"


def _r_cancel_order(args: dict, ctx: ChatContext) -> dict:
    res = base._h_cancel_order({"order_id": str(args.get("order_id"))})
    ctx.changed = True
    return res


def _d_append_note(args: dict) -> str:
    content = str(args.get("content") or "").strip()
    if len(content) < 10:
        raise ToolError("content is too short to be worth logging")
    if len(content) > 8000:
        raise ToolError("content too long (max 8000 chars)")
    return f"Append to memory/research_log.md:\n\n{content[:600]}{'…' if len(content) > 600 else ''}"


def _r_append_note(args: dict, ctx: ChatContext) -> dict:
    content = str(args.get("content") or "").strip()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    n = memory.append("research_log", f"### {stamp} — Desk note\n{content}")
    ctx.changed = True
    return {"ok": True, "bytes_appended": n}


_STRATEGY_PATH = memory.MEMORY_DIR / "strategy.md"


def _strategy_edit(args: dict) -> tuple[str, str]:
    """Return (new_full_text, human_summary) or raise ToolError."""
    mode = str(args.get("mode") or "replace")
    new_text = str(args.get("new_text") or "")
    current = _STRATEGY_PATH.read_text(encoding="utf-8") if _STRATEGY_PATH.exists() else ""
    if mode == "append":
        if len(new_text.strip()) < 5:
            raise ToolError("new_text is empty")
        updated = current.rstrip("\n") + "\n\n" + new_text.strip() + "\n"
        summary = f"Append to strategy.md:\n\n{new_text.strip()[:800]}"
    elif mode == "replace":
        old_text = str(args.get("old_text") or "")
        if len(old_text.strip()) < 5:
            raise ToolError("old_text must quote the exact existing passage to replace (read_memory('strategy') first)")
        n = current.count(old_text)
        if n == 0:
            raise ToolError("old_text was not found verbatim in strategy.md — copy it exactly from read_memory('strategy')")
        if n > 1:
            raise ToolError(f"old_text occurs {n} times; include more surrounding text so it is unique")
        updated = current.replace(old_text, new_text, 1)
        summary = f"Edit strategy.md\n\n− {old_text.strip()[:500]}\n\n+ {new_text.strip()[:500] or '(delete)'}"
    else:
        raise ToolError("mode must be 'replace' or 'append'")
    if len(updated.encode("utf-8")) > memory.MAX_WRITE_BYTES:
        raise ToolError("strategy.md would exceed the 64 KB cap")
    return updated, summary


def _d_edit_strategy(args: dict) -> str:
    _, summary = _strategy_edit(args)
    return summary + "\n\nThe routines read the updated rulebook on their next run."


def _r_edit_strategy(args: dict, ctx: ChatContext) -> dict:
    updated, _ = _strategy_edit(args)
    # ponytail: single .bak, not versioned — git history is the real undo.
    bak = _STRATEGY_PATH.with_name(_STRATEGY_PATH.name + ".bak")
    if _STRATEGY_PATH.exists():
        bak.write_bytes(_STRATEGY_PATH.read_bytes())
    tmp = _STRATEGY_PATH.with_name(_STRATEGY_PATH.name + ".tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, _STRATEGY_PATH)
    ctx.changed = True
    return {"ok": True, "bytes": len(updated.encode("utf-8")), "backup": bak.name}


def _d_run_routine(args: dict) -> str:
    name = str(args.get("name") or "")
    if name not in base.ALL_ROUTINES:
        raise ToolError(f"name must be one of {list(base.ALL_ROUTINES)}")
    recent = datetime.now(timezone.utc) - timedelta(minutes=30)
    with SessionLocal() as s:
        running = s.scalars(
            select(LLMRun).where(LLMRun.status == "running").where(LLMRun.started_at >= recent).limit(1)
        ).first()
    if running:
        raise ToolError(f"a {running.routine} run is already in progress (started {_iso(running.started_at)})")
    provider = settings.llm_provider
    model = settings.llm_model_codex if provider == "codex_oauth" else settings.llm_model
    lines = [f"Run the {name} routine now on {provider} / {model}."]
    if name in ("execute", "midday"):
        try:
            if not base._alpaca().market_is_open():
                lines.append("⚠ Market is closed: place_buy / place_sell will refuse, so this run can only research and log.")
        except Exception:
            pass
    if settings.dry_run:
        lines.append("DRY_RUN is on — any orders it decides on are recorded, not sent.")
    lines.append("Runs in the background (2–5 min). Watch The Machine on the overview page.")
    return "\n".join(lines)


def _r_run_routine(args: dict, ctx: ChatContext) -> dict:
    name = str(args.get("name"))
    from bot.llm.runner import run_routine

    def _go() -> None:
        try:
            run_routine(name)
        except Exception as exc:  # pragma: no cover — logged, the LLMRun row carries status
            logger.exception("desk-triggered routine {} crashed: {}", name, exc)

    threading.Thread(target=_go, name=f"desk-{name}", daemon=True).start()
    ctx.changed = True
    return {"started": True, "routine": name, "note": "running in background; poll get_llm_runs for the result"}


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_NO_ARGS = {"type": "object", "properties": {}}


def _build() -> dict[str, ChatTool]:
    tools = [
        # ---- reads ----
        ChatTool(
            "get_bot_status",
            "Bot health + settings in one call: DRY_RUN, routine provider/model, risk-appetite dial and "
            "its effective caps, market regime, next scheduled routine, the last 3 LLM routine runs "
            "(status + summary), and recent scheduler jobs. Start here for 'what is the bot doing'.",
            _NO_ARGS, _h_bot_status, lambda a: "Checking bot status",
        ),
        ChatTool(
            "get_portfolio",
            "Live Alpaca account: equity, cash, buying power, and every position with qty, avg cost, "
            "market price, unrealized P/L ($ and %), weight, sector, and the buy thesis on record.",
            _NO_ARGS, _h_portfolio, lambda a: "Reading the book",
        ),
        ChatTool(
            "get_quotes", "Latest mid prices for up to 25 symbols.",
            {"type": "object", "properties": {"symbols": {"type": "array", "items": {"type": "string"}}}, "required": ["symbols"]},
            _reuse("get_price_snapshot"), lambda a: f"Quoting {', '.join(map(str, a.get('symbols') or []))[:40]}",
        ),
        ChatTool(
            "get_recent_trades",
            "Recent bot + manual trades from the local ledger with the reason/thesis for each.",
            {"type": "object", "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "ticker": {"type": "string"}}},
            _h_recent_trades, lambda a: "Reading recent trades",
        ),
        ChatTool(
            "get_llm_runs",
            "History of the scheduled LLM routines (premarket / execute / midday / close / weekly_review): "
            "status, tools used, tokens, and the model's own summary of what it did. Use for 'what did "
            "the bot do this morning' or 'why did the execute run fail'.",
            {"type": "object", "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                "routine": {"type": "string", "enum": list(base.ALL_ROUTINES)}}},
            _h_llm_runs, lambda a: "Reading routine history",
        ),
        ChatTool(
            "get_performance_stats",
            "Scorecard: alpha vs SPY since inception, hit rate, profit factor, avg win/loss, best/worst "
            "closed trades, per-signal attribution, and risk-adjusted stats vs SPY (Sharpe, Sortino, "
            "max drawdown, beta, alpha, information ratio; since inception and last 90d).",
            _NO_ARGS, _reuse("get_performance_stats"), lambda a: "Computing performance",
        ),
        ChatTool(
            "get_quant_scores",
            "Deterministic factor scorecard (momentum, 52w high, reversal, low vol, earnings drift, "
            "politician flow) with a percentile rank across the stock universe and each factor's "
            "measured IC on our data. Pass symbols, or none for today's top/bottom names.",
            {"type": "object", "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "top": {"type": "integer", "minimum": 1, "maximum": 20},
            }},
            _reuse("get_quant_scores"), lambda a: "Scoring factors",
        ),
        ChatTool(
            "get_signal_study",
            "Event study vs SPY: what the bot's buys, politician disclosures (by chamber and member) "
            "and 13F increases returned 5 and 20 sessions later. Which signal sources actually work.",
            _NO_ARGS, _reuse("get_signal_study"), lambda a: "Running the signal study",
        ),
        ChatTool(
            "get_market_regime",
            "Today's macro snapshot: VIX, SPY trend, 10Y-2Y spread, breadth, regime label.",
            _NO_ARGS, _reuse("get_market_regime"), lambda a: "Reading market regime",
        ),
        ChatTool(
            "get_market_snapshot",
            "LIVE market conditions from Alpaca: SPY/QQQ/DIA/IWM, TLT/GLD, and the 11 sector ETFs with "
            "last price and 1d/5d/20d % moves, sector breadth today, market_open flag and the regime "
            "label. The first call for 'what is the market doing' or before picking new names.",
            _NO_ARGS, _h_market_snapshot, lambda a: "Reading the market tape",
        ),
        ChatTool(
            "get_recent_news",
            "Scraped headlines from the local news DB (CNBC / Yahoo / MarketWatch / Seeking Alpha…) with "
            "sentiment. Optional ticker filter.",
            {"type": "object", "properties": {
                "ticker": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 30},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25}}},
            _h_recent_news, lambda a: f"Reading news{(' on ' + str(a.get('ticker'))) if a.get('ticker') else ''}",
        ),
        ChatTool(
            "get_signals",
            "Politician (House + Senate PTR) and 13F investor signals from the local DB.",
            {"type": "object", "properties": {
                "kind": {"type": "string", "enum": ["politician", "investor", "all"]},
                "ticker": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 180},
                "limit": {"type": "integer", "minimum": 1, "maximum": 40}}},
            _h_signals, lambda a: "Reading insider signals",
        ),
        ChatTool(
            "get_politician_trades",
            "Politician trades by name and/or ticker with chamber + source URL ('what did Pelosi buy').",
            {"type": "object", "properties": {
                "name": {"type": "string"}, "ticker": {"type": "string"},
                "days": {"type": "integer", "minimum": 1, "maximum": 180}}},
            _reuse("get_politician_trades"), lambda a: f"Looking up {a.get('name') or a.get('ticker') or 'politician trades'}",
        ),
        ChatTool(
            "get_upcoming_earnings",
            "Upcoming earnings for universe tickers with last-4-quarter surprise %.",
            {"type": "object", "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 30}}},
            _reuse("get_upcoming_earnings"), lambda a: "Checking earnings calendar",
        ),
        ChatTool(
            "read_memory",
            "Read a bot memory file: strategy (rulebook), playbook (research method), catalysts (macro "
            "calendar), portfolio (last snapshot), trade_log, research_log (daily notes, tail only).",
            {"type": "object", "properties": {"name": {"type": "string", "enum": list(memory.ALL_MEMORY)}}, "required": ["name"]},
            _reuse("read_memory"), lambda a: f"Reading {a.get('name')}.md",
        ),
        ChatTool(
            "get_equity_history",
            "Daily equity vs SPY close for the last N days with both returns. Prefer show_chart to display it.",
            {"type": "object", "properties": {"days": {"type": "integer", "minimum": 2, "maximum": 365}}},
            _h_equity_history, lambda a: "Reading equity history",
        ),
        ChatTool(
            "get_price_history",
            "Daily closes for a universe ticker over the last N days.",
            {"type": "object", "properties": {"ticker": {"type": "string"}, "days": {"type": "integer", "minimum": 2, "maximum": 365}}, "required": ["ticker"]},
            _h_price_history, lambda a: f"Price history for {a.get('ticker')}",
        ),
        ChatTool(
            "get_job_runs", "Recent scheduler jobs (news ticks, regime, earnings, senate, sync…) with status.",
            {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}},
            _h_job_runs, lambda a: "Reading scheduler jobs",
        ),
        ChatTool(
            "list_open_orders", "Open (unfilled) orders at Alpaca, including trailing stops.",
            _NO_ARGS, _reuse("list_open_orders"), lambda a: "Listing open orders",
        ),
        ChatTool(
            "lookup_company", "Company profile: name, sector, industry, description, market cap (yfinance).",
            {"type": "object", "properties": {"ticker": {"type": "string"}}, "required": ["ticker"]},
            _h_company, lambda a: f"Looking up {a.get('ticker')}",
        ),
        ChatTool(
            "web_search",
            "Search recent news headlines (Google News) for anything the local feed may lack. "
            "Returns title, source, URL. Follow up with fetch_page for the body.",
            {"type": "object", "properties": {"query": {"type": "string", "minLength": 3, "maxLength": 200}}, "required": ["query"]},
            _reuse("web_search"), lambda a: f"Searching: {str(a.get('query'))[:50]}",
        ),
        ChatTool(
            "fetch_page", "Fetch a web page and return its readable text (first 6000 chars).",
            {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
            _h_fetch_page, lambda a: f"Reading {str(a.get('url'))[:60]}",
        ),
        # ---- UI ----
        ChatTool(
            "show_chart",
            "Render a chart inline in the chat. kind: equity_vs_spy (days), ticker_price (ticker, days), "
            "positions_pnl, sector_weights, or custom (series=[{name, points:[{x,y}]}], type line|bar, "
            "y_format usd|pct|num). Data is built server-side; you get back a digest to comment on.",
            {"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(_CHART_KINDS)},
                "days": {"type": "integer", "minimum": 2, "maximum": 365},
                "ticker": {"type": "string"},
                "title": {"type": "string"},
                "type": {"type": "string", "enum": ["line", "bar"]},
                "y_format": {"type": "string", "enum": ["usd", "pct", "num"]},
                "series": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string"},
                    "points": {"type": "array", "items": {"type": "object", "properties": {
                        "x": {"type": "string"}, "y": {"type": "number"}}, "required": ["x", "y"]}}},
                    "required": ["name", "points"]}}},
                "required": ["kind"]},
            _h_show_chart, lambda a: f"Charting {a.get('kind')}",
        ),
        ChatTool(
            "open_page", "Navigate the dashboard to a page: / (overview), /positions, /trades, /news, /signals.",
            {"type": "object", "properties": {"path": {"type": "string", "enum": list(_PAGES)}}, "required": ["path"]},
            _h_open_page, lambda a: f"Opening {a.get('path')}",
        ),
        # ---- writes (confirm-gated) ----
        ChatTool(
            "place_trade",
            "Place ONE manual market order on the paper account. Provide exactly one of qty or notional_usd. "
            "Bypasses the bot's soft caps (it is the user's override) but opens a confirmation card the "
            "user must approve. After hours the order queues for the next open. For several orders use "
            "place_trades instead. Only call it when the user clearly asked to trade.",
            {"type": "object", "properties": {
                "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "qty": {"type": "number"},
                "notional_usd": {"type": "number"},
                "note": {"type": "string", "maxLength": 200},
                "allow_after_hours": {"type": "boolean", "description": "default true: queue when the market is closed"}},
                "required": ["symbol", "side"]},
            _r_place_trade, lambda a: f"{str(a.get('side', '')).upper()} {a.get('symbol')}",
            write=True, describe=_d_place_trade,
        ),
        ChatTool(
            "place_trades",
            "Place a PLAN of up to 12 manual market orders in one confirmation card (rebalances, 'deploy "
            "cash', several buys at once). Each order: symbol, side, exactly one of qty or notional_usd, "
            "optional note (the thesis, ≤200 chars). The card shows every line, totals and the resulting "
            "cash %. After hours the orders queue for the next open. Only call it when the user clearly "
            "asked to trade.",
            {"type": "object", "properties": {
                "orders": {"type": "array", "minItems": 1, "maxItems": _MAX_BATCH_ORDERS, "items": {"type": "object", "properties": {
                    "symbol": {"type": "string"},
                    "side": {"type": "string", "enum": ["buy", "sell"]},
                    "qty": {"type": "number"},
                    "notional_usd": {"type": "number"},
                    "note": {"type": "string", "maxLength": 200}},
                    "required": ["symbol", "side"]}},
                "allow_after_hours": {"type": "boolean", "description": "default true: queue when the market is closed"}},
                "required": ["orders"]},
            _r_place_trades,
            lambda a: f"{len(a.get('orders') or [])} orders: " + ", ".join(
                f"{str(o.get('side', '')).upper()} {o.get('symbol')}" for o in (a.get("orders") or [])[:6] if isinstance(o, dict)
            ) + ("…" if len(a.get("orders") or []) > 6 else ""),
            write=True, describe=_d_place_trades,
        ),
        ChatTool(
            "set_risk_appetite",
            "Move the risk-appetite dial: -2 defensive, -1 cautious, 0 neutral, +1 assertive, +2 aggressive. "
            "Scales the bot's per-buy size, fresh names/day, trailing stop and midday cut. Requires confirmation.",
            {"type": "object", "properties": {"level": {"type": "integer", "minimum": -2, "maximum": 2}}, "required": ["level"]},
            _r_set_appetite, lambda a: f"Set appetite to {a.get('level')}",
            write=True, describe=_d_set_appetite,
        ),
        ChatTool(
            "set_trailing_stop",
            "Attach or replace the trailing stop on a held position. trail_percent is a fraction (0.07 = 7%), "
            "valid 3–25%. Requires confirmation.",
            {"type": "object", "properties": {"symbol": {"type": "string"}, "trail_percent": {"type": "number"}}, "required": ["symbol", "trail_percent"]},
            _r_set_trailing_stop, lambda a: f"Trailing stop on {a.get('symbol')}",
            write=True, describe=_d_set_trailing_stop,
        ),
        ChatTool(
            "cancel_order", "Cancel an open Alpaca order by id (from list_open_orders). Requires confirmation.",
            {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]},
            _r_cancel_order, lambda a: "Cancel order",
            write=True, describe=_d_cancel_order,
        ),
        ChatTool(
            "append_research_note",
            "Append a dated note to research_log.md — the bot's routines read this ledger, so it is how "
            "the user hands the bot an idea, a watch item, or a constraint for tomorrow. Requires confirmation.",
            {"type": "object", "properties": {"content": {"type": "string"}}, "required": ["content"]},
            _r_append_note, lambda a: "Add research note",
            write=True, describe=_d_append_note,
        ),
        ChatTool(
            "edit_strategy",
            "Change the bot's rulebook memory/strategy.md. mode 'replace' swaps one exact existing passage "
            "(old_text, copied verbatim from read_memory('strategy')) for new_text; mode 'append' adds new_text "
            "at the end. Takes effect on the next routine. Requires confirmation.",
            {"type": "object", "properties": {
                "mode": {"type": "string", "enum": ["replace", "append"]},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"}},
                "required": ["mode", "new_text"]},
            _r_edit_strategy, lambda a: f"Edit strategy.md ({a.get('mode')})",
            write=True, describe=_d_edit_strategy,
        ),
        ChatTool(
            "run_routine",
            "Fire one of the scheduled LLM routines right now (premarket / execute / midday / close / "
            "weekly_review) in the background using the bot's normal provider. Requires confirmation.",
            {"type": "object", "properties": {"name": {"type": "string", "enum": list(base.ALL_ROUTINES)}}, "required": ["name"]},
            _r_run_routine, lambda a: f"Run {a.get('name')} now",
            write=True, describe=_d_run_routine,
        ),
    ]
    # Each feature area contributes its Desk tools from its own module
    # (agent control, rules, intel, lab) so they never edit this file.
    from bot.llm import chat_tools_agent, chat_tools_intel, chat_tools_lab, chat_tools_rules
    for mod in (chat_tools_agent, chat_tools_rules, chat_tools_intel, chat_tools_lab):
        tools.extend(mod.tools())
    reg = {t.name: t for t in tools}
    assert len(reg) == len(tools), "duplicate Desk tool name"
    for t in tools:
        assert not t.write or t.describe is not None, f"write tool {t.name} needs describe()"
    return reg


REGISTRY: dict[str, ChatTool] = _build()


def definitions() -> list[dict]:
    return [t.definition for t in REGISTRY.values()]


def get(name: str) -> ChatTool | None:
    return REGISTRY.get(name)
