"""Desk tools for the intelligence layer (all read-only, local DB only): the
Portfolio Digest, PORT-lite attribution, the strategy-drift audit, the
events timeline and the ranked screener."""
from __future__ import annotations

import json
from datetime import datetime

from bot import intel
from bot.llm.chat_tools import ChatContext, ChatTool, ToolError, _int

_LANE_IDS = [i for i, _ in intel._LANES]
# Keep the timeline under the Desk's tool-result cap: next routines, latest
# filings and fires, every macro date.
_LANE_CAP = {"routines": (5, "first"), "earnings": (30, "first"), "filings": (15, "last"), "rules": (15, "last")}


def _h_digest(args: dict, ctx: ChatContext) -> dict:
    return intel.digest()


def _h_attribution(args: dict, ctx: ChatContext) -> dict:
    return intel.attribution(_int(args, "days", 30, 1, 365))


def _h_drift(args: dict, ctx: ChatContext) -> dict:
    return intel.drift()


def _h_timeline(args: dict, ctx: ChatContext) -> dict:
    out = intel.timeline(_int(args, "days", 14, 1, 60))
    want = set(args.get("lanes") or _LANE_IDS)
    items = []
    for lane in _LANE_IDS:
        if lane in want:
            rows = [i for i in out["items"] if i["lane"] == lane]
            n, end = _LANE_CAP.get(lane, (len(rows), "first"))
            items += rows[:n] if end == "first" else rows[-n:]
    out["items"] = sorted(items, key=lambda i: datetime.fromisoformat(i["at"]))
    return out


def _json_list(raw, name: str):
    if isinstance(raw, str):  # local models sometimes send the array as a JSON string
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ToolError(f"{name} must be an array of objects")
    return raw or None


def _h_screen(args: dict, ctx: ChatContext) -> dict:
    try:
        return intel.screen(_json_list(args.get("filters"), "filters"), _json_list(args.get("rank_by"), "rank_by"),
                            limit=_int(args, "limit", 10, 1, 25), universe=str(args.get("universe") or "full"))
    except intel.ScreenError as exc:
        raise ToolError(str(exc))


_SCREEN_DESC = (
    "Screen and rank stocks from the local DB (no live quotes). Translate the user's words into `filters` "
    "(every one must hold) and `rank_by` (what 'best' means). Metric ids — percents are percent points "
    "(-7 means -7%): price ($); day_change_pct (%, today vs prior close); ret_20d_pct (%, 20-day return); "
    "rsi14 (0-100: under 30 oversold, over 70 overbought); sma50_gap_pct and sma200_gap_pct (% above (+) or "
    "below (-) the 50/200-day average); sentiment_24h (mean news sentiment, -1 to +1); news_count_24h "
    "(headlines in 24h); politician_buys_7d (congressional buys in 7 days); earnings_in_days (days to the "
    "next report); held names only: pnl_pct, from_peak_pct, weight_pct. ops: < <= > >= == !=. A name "
    "missing a filtered metric is excluded. rank_by = [{metric, weight, direction: high|low}]; omit it to "
    "rank by 20-day momentum + sentiment + politician buys. universe: full (default) or held.\n"
    "Example 1, 'oversold names politicians are buying': filters=[{metric:'rsi14',op:'<',value:35},"
    "{metric:'politician_buys_7d',op:'>=',value:1}], rank_by=[{metric:'politician_buys_7d',weight:2,"
    "direction:'high'},{metric:'rsi14',weight:1,direction:'low'}].\n"
    "Example 2, 'uptrends with good news flow': filters=[{metric:'sma50_gap_pct',op:'>',value:0},"
    "{metric:'sma200_gap_pct',op:'>',value:0}], rank_by=[{metric:'sentiment_24h',weight:2,direction:'high'},"
    "{metric:'ret_20d_pct',weight:1,direction:'high'}].\n"
    "Each result carries a 0-100 score and short reasons; quote them."
)


def tools() -> list[ChatTool]:
    days = {"type": "object", "properties": {"days": {"type": "integer"}}}
    clause = {"type": "object", "properties": {"metric": {"type": "string"}, "op": {"type": "string"},
                                               "value": {"type": "number"}}, "required": ["metric", "op", "value"]}
    rank = {"type": "object", "properties": {"metric": {"type": "string"}, "weight": {"type": "number"},
                                             "direction": {"type": "string", "enum": ["high", "low"]}},
            "required": ["metric"]}
    return [
        ChatTool(
            "get_digest",
            "Portfolio Digest: day P/L ($ and %), SPY's day and the gap in points, the top $ driver and top % "
            "mover among holdings, held names reporting within 7 days, bot vs SPY since inception, a headline "
            "and bullets. Use for 'how did we do today' / 'what moved the book'.",
            {"type": "object", "properties": {}},
            _h_digest, lambda a: "Reading the portfolio digest",
        ),
        ChatTool(
            "get_attribution",
            "Where returns came from over the last `days` (default 30). by_sector is Brinson-lite vs each "
            "sector's ETF: allocation = being in that sector instead of SPY, selection = our names vs their "
            "sector ETF, in percent points of portfolio return (Cash row included). by_source = realized P/L "
            "by signal kind (politician / investor / unattributed); by_sleeve = realized + unrealized P/L by "
            "who bought (llm / loop / desk / ...). totals compare the account with SPY.",
            days, _h_attribution, lambda a: f"Attributing {a.get('days', 30)}d of returns",
        ),
        ChatTool(
            "get_drift_report",
            "Strategy-drift audit against strategy.md: thesis on record, holding period vs the 1-8 week "
            "horizon, sector concentration vs the 25% cap, cash vs the 8% reserve, stop protection, "
            "single-name weight vs the dial cap, name count vs the 8-25 target, bond ETFs. Each check is "
            "ok | watch | breach with severity 0-3 and the symbols involved.",
            {"type": "object", "properties": {}},
            _h_drift, lambda a: "Auditing strategy drift",
        ),
        ChatTool(
            "get_timeline",
            "Events on one timeline: earnings (held names and the universe), macro (FOMC decisions, CPI, "
            "jobs report), upcoming routine runs, politician/13F filings from the last 14 days, and alert / "
            "Loop / brief fires from the last 14 days. days = forward window (default 14). lanes narrows "
            f"it: any of {', '.join(_LANE_IDS)}.",
            {"type": "object", "properties": {"days": {"type": "integer"},
                                              "lanes": {"type": "array", "items": {"type": "string",
                                                                                   "enum": _LANE_IDS}}}},
            _h_timeline, lambda a: "Reading the events timeline",
        ),
        ChatTool(
            "screen_stocks", _SCREEN_DESC,
            {"type": "object", "properties": {
                "filters": {"type": "array", "items": clause}, "rank_by": {"type": "array", "items": rank},
                "limit": {"type": "integer"}, "universe": {"type": "string", "enum": ["full", "held"]}}},
            _h_screen, lambda a: "Screening the universe",
        ),
    ]
