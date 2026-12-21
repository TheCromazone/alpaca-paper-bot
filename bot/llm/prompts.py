"""System + user prompt templates for the five routines.

The system prompt is split into three pieces so the largest chunk (strategy.md)
sits behind an Anthropic prompt-cache breakpoint — subsequent routines the
same day read it at cache-read pricing instead of full input-token pricing.
That alone cuts our daily LLM bill by 3-5×.
"""
from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from bot.config import settings
from bot.llm import memory
from bot.risk import appetite_profile
from bot.signals import regime as regime_mod

# ---- Prelude (short, not cached) ------------------------------------------
# Things that change every call go here: today's date, dry-run flag, budget
# remaining. Keeping this small keeps the cache-miss bill small on tail calls.

PRELUDE_TEMPLATE = """You are the portfolio manager for a paper Alpaca trading account.
Today is {date_iso}. Current UTC time: {now_iso}.

DRY_RUN={dry_run}. Daily LLM budget remaining: ${budget_remaining:.2f}.

Market regime: {regime_label}{regime_detail}

Risk-appetite dial (user-set): {appetite_label} ({appetite_level:+d}). Today's
handler-enforced caps: {appetite_pct:.1%} of equity per buy, {appetite_new_names}
fresh name(s)/day, {appetite_trail:.0%} auto trailing stop, cut losers at
-{appetite_cut:.0%} from cost, all picks together ≤ {appetite_picks:.0%} of equity
(the rest is the SPY core). {appetite_stance}

Earnings blackout today (place_buy refuses these; a name clears the day after
it reports): {blackout}
{core_line}
Use the tools provided to read memory, research the market, and execute trades.
Never fabricate prices or positions — always use a tool to look them up. The
tool layer enforces hard caps on order size, position count, trailing stops,
and wash-trade windows; if a tool returns is_error=true, re-think the trade
rather than retrying. Call get_market_regime / get_upcoming_earnings /
get_politician_trades when you need the richer context behind the headline
regime label. When you're done with the routine's objective, stop calling
tools and emit a short plain-text summary of what you did.
"""

CORE_LINE_TEMPLATE = """
Core sleeve: code keeps idle cash in {core} and sells it automatically to fund
your buys, so get_portfolio shows a large {core} position and little cash. That
is expected: treat {core} as cash, never sell or trim it, and size buys against
equity. The bar for a pick is beating the index from here; an idea you don't
expect to beat it is a pass, because the core already owns the index.
"""

# ---- Strategy block (cached via cache_control: ephemeral) -----------------
# The whole of memory/strategy.md is injected here. Anthropic's prompt cache
# keyed on exact-bytes match of the cached segment, so any edit to
# strategy.md correctly busts the cache on the next routine.

STRATEGY_BLOCK_TEMPLATE = """<strategy_file path="memory/strategy.md">
{strategy_text}
</strategy_file>
"""

# ---- Per-routine user prompts (short, not cached) -------------------------

PREMARKET_PROMPT = """Routine: pre-market research. No trades are placed this routine — you are
strictly researching.

Do the following in order:
1. Call read_memory('playbook') ONCE up front. It distils the
   idea-generation, earnings-preview, and catalyst-taxonomy rubrics from
   Anthropic's equity-research playbook — every step below is a direct
   application of it. If you've already read it earlier today, skip.
2. Call read_memory('portfolio') and read_memory('research_log') to see the
   current book and yesterday's notes. Call read_memory('catalysts') to see
   the macro calendar — flag any FOMC/CPI/jobs event in the next 7 days.
3. Call get_upcoming_earnings(days=7). For each held position reporting
   this week, the playbook's §2 "Earnings preview" applies — you must
   deliver a bull/base/bear scenario in research_log, not just a thesis.
4. Call web_search two or three times for overnight and early-morning
   catalysts (macro, earnings, sector-moving news). Vary the queries; don't
   waste searches on duplicates. Note: web_search is capped per
   conversation, so spend it on what get_recent_news can't tell you.
5. For each candidate ticker you're considering, call get_recent_news to
   see what our scraped feed has on it, and get_recent_signals to check
   for politician or 13F tailwinds. Call get_quant_scores once with your
   candidates (or with no symbols for today's top-ranked names, a good
   idea source): it is the deterministic factor view, and its
   factor_status says which factors have actually predicted returns here.
   An idea in the bottom quintile needs its thesis to say why the tape is
   wrong.
6. Append a dated section to research_log.md using append_memory. The
   format below is the playbook's §1 idea-presentation template, mandatory
   — every field must be filled. If you can't fill all five fields for an
   idea, drop the idea. Quality > quantity; 2-3 ideas is the target.
   An idea is something execute can buy at 09:30 today. A name in today's
   earnings blackout (listed in the system prompt) is not one: give it one
   Watch line and spend the idea slots on names that can be bought.

    ## YYYY-MM-DD
    ### Pre-market
    Macro context: <one line if a FOMC/CPI/jobs event is within 7 days,
    else "no binary macro this week.">
    Watch (blackout): <TICKER clears YYYY-MM-DD — what the print must show; or "none">

    - **TICKER** (~$notional): one-line catalyst statement.
      - Why mispriced: <one sentence — what consensus has wrong>
      - What market is missing: <one sentence — the variant view>
      - Datable catalyst: <event + date in next 1-8 weeks>
      - Key risk (what makes this wrong): <one sentence>
      - Sources: <2-3 URLs from web_search>

    Earnings prep (only if a held position reports within 5 trading days):
    - **TICKER** reports {date} {pre/post}:
      - Bull:  rev $X (+Y%), EPS $Z, key driver: {metric}
      - Base:  rev $X (+Y%), EPS $Z, key driver: {metric}
      - Bear:  rev $X (+Y%), EPS $Z, key driver: {metric}
      - Action: hold full / trim N% / exit before

When the section is written, stop — do not place orders. The execute
routine reads what you wrote and does the buying.
"""

EXECUTE_PROMPT = """Routine: market-open execution. The execute window is the one place buys
happen. You have ~10 minutes to decide and act before this routine's context
goes stale.

Do the following in order:
1. Call read_memory('research_log') to read today's Pre-market section.
2. Call get_portfolio to confirm live account state. Do NOT trust stale
   portfolio.md — always get fresh numbers from the tool.
3. For each idea you still believe, call place_buy(symbol, notional_usd,
   thesis). The dial's trailing stop (see today's caps above) is attached
   automatically. Handler-enforced hard rules: in a risk_off regime the
   per-buy cap halves and only 1 fresh name/day is allowed; buys are
   rejected within 7 calendar days of the symbol's earnings report (a
   pre-print "earnings catalyst" entry earned nothing vs SPY on our data,
   at much higher variance); all picks together are capped by the pick
   budget in today's caps; a name more
   volatile than 35% annualized, or moving with the book you hold, gets a
   smaller cap (review_buy's size_note / max_notional says how much), so
   size to max_notional. If place_buy returns is_error=true, read the reason and move on
   — do not hack around the validation. The thesis arg must be ≥120 chars
   (handler-enforced) and follow the playbook §1 5-field structure:
   catalyst, why-mispriced, variant view, datable catalyst, key risk. Lift
   it from your Pre-market research_log entry — don't paraphrase, copy.
   Call review_buy with the same arguments first: it runs every cap and
   places nothing, so a blocked idea costs no failed order. place_buy may
   return status 'queued' — the user has this routine on APPROVE and will
   approve it on the dashboard; that is success, don't retry. If a tool says
   the agent is PAUSED, place nothing more.
   For every Pre-market idea you decide NOT to buy, call
   log_decision(symbol, 'skip', reason) so the user sees why.
4. After all buys, call write_memory('portfolio', <markdown snapshot>) with
   the fresh book. Format:

    # Portfolio — as of YYYY-MM-DD HH:MM UTC
    Equity: $X   Cash: $Y   Buying power: $Z
    | Ticker | Qty | Avg cost | Mkt price | Mkt value | Unrealized P/L |
    |---|---|---|---|---|---|
    | ... |

5. Append a brief Execute subsection to research_log.md summarising what you
   bought and what you skipped and why.
"""

MIDDAY_PROMPT = """Routine: midday risk scan. Cut losers, tighten winners, do not open fresh
positions.

Do the following:
1. Call get_portfolio.
2. For each position down MIDDAY_CUT_PCT or more from avg_cost, call
   place_sell(symbol, 'all', reason). Use a reason string that names the
   stop-loss rule. A 'queued' result means the user approves sells on the
   dashboard — that is success. If a tool says the agent is PAUSED, stop.
3. For each position up 15% or more from avg_cost, call set_trailing_stop
   with a tighter trail (7%) to lock in gains.
   For a position within 3 points of the cut that you keep, call
   log_decision(symbol, 'hold', reason) — the user's feed shows it was
   checked, not missed.
4. Append a Midday subsection to research_log.md summarising the actions.
5. Regenerate portfolio.md with the post-midday state.
"""

CLOSE_PROMPT = """Routine: market close wrap-up. No trades — this is a log-only routine.

Do the following:
1. Call get_portfolio.
2. Read this morning's portfolio snapshot from memory (read_memory('portfolio')
   gives you the state at execute-time — it'll be overwritten at the end of
   this routine).
3. Append a Close subsection to research_log.md with: day P/L (dollars and
   percent), top winner, top loser, one thing to watch going into tomorrow.
   End the line with cumulative standing from get_performance_stats — e.g.
   "vs SPY since inception: +X.X pts" — so the daily note tracks the only
   number that matters.
4. Regenerate portfolio.md with the closing state.
"""

WEEKLY_REVIEW_PROMPT = """Routine: Friday weekly review. Post-mortem on the week.

Do the following:
1. read_memory('playbook') — §4 has the weekly-review rubric. Apply it.
2. Call get_performance_stats FIRST — it returns your hard numbers: alpha
   vs SPY since inception, hit rate, profit factor, avg win/loss, your
   best/worst closed trades with exit reasons, and risk_adjusted_vs_spy
   (Sharpe, Sortino, max drawdown, beta, alpha, information ratio, since
   inception and last 90d). Anchor the whole review in these; do NOT
   estimate P&L from memory. Then call get_signal_study (what our buys,
   politician disclosures and 13F increases did vs SPY 5/20 sessions later)
   and get_quant_scores (which factors are alive, dead or reversed on our
   data). A proposed strategy edit must cite one of these numbers.
   get_signal_study's shadow_flow_basket is a pre-registered mechanical
   strategy (politician-buy basket, no capital): report its running result
   each week, and propose giving it real capital only once both t_vs_spy
   and t_vs_equal_weight are ≥ 2.
3. read_memory('research_log') and read_memory('trade_log') — look at the
   last five trading days' entries.
4. Score the week per playbook §4: reconcile get_performance_stats' numbers
   against your theses — which catalysts actually paid, which exits were
   premature stops vs genuine thesis breaks, ONE concrete process change,
   and the next week's 3-5 idea pipeline.
4. (Optional) web_search for narratives you may have missed — earnings
   surprises, sector rotations you weren't positioned for.
5. Append a `## Weekly review YYYY-MM-DD` section to research_log.md
   following the playbook §4 structure. End with up to 3 proposed edits
   to strategy.md (in plain text — you CANNOT write strategy.md yourself;
   the user applies edits manually). Also propose any catalysts.md
   additions for the upcoming week (stock-specific catalysts only — the
   macro calendar is hand-maintained).
"""

FLASH_PROMPT = """Routine: flash brief. A market trigger just fired: TRIGGER_TEXT

This is research only — no orders exist in your toolbox. In at most ~6 tool
calls:
1. get_portfolio and get_market_regime: what does the trigger mean for the
   book right now?
2. get_recent_news for the 2-3 most exposed holdings (and web_search once if
   the trigger is macro).
3. Append to research_log.md with append_memory:

    ### Flash brief HH:MM ET — <trigger in a few words>
    - What happened: <one line, with the number>
    - Exposure: <which holdings, $ and % of equity>
    - Read: <is it noise or a regime change — one line>
    - For midday / tomorrow's execute: <one concrete instruction or "none">

Then stop.
"""

ROUTINE_PROMPTS: dict[str, str] = {
    "premarket":      PREMARKET_PROMPT,
    "execute":        EXECUTE_PROMPT,
    "midday":         MIDDAY_PROMPT,
    "close":          CLOSE_PROMPT,
    "weekly_review":  WEEKLY_REVIEW_PROMPT,
    "flash":          FLASH_PROMPT,
}

# The trigger a flash brief answers (set by bot/routines/flash.py).
FLASH_TRIGGER: ContextVar[str] = ContextVar("flash_trigger", default="manual request from the user")


def build_system_messages(
    budget_remaining_usd: float,
    *,
    provider: str = "anthropic",
) -> list[dict]:
    """Return the list of content blocks for the system prompt.

    Returns two blocks: the prelude and the strategy block. On the
    Anthropic path the strategy block carries ``cache_control: ephemeral``
    so subsequent same-day routines read it at cache-read pricing. On the
    Codex/Plus path (``provider="codex_oauth"``) the cache_control flag is
    stripped — that backend has no equivalent prompt-cache primitive and
    the converter would treat the field as unknown noise.
    """
    now = datetime.now(timezone.utc)
    snap = regime_mod.latest()
    if snap and snap.get("regime_label"):
        regime_label = snap["regime_label"]
        # Compact one-liner the model can parse for sizing decisions.
        bits = []
        if snap.get("vix") is not None:
            d5 = snap.get("vix_5d_change")
            bits.append(f"VIX {snap['vix']:.1f}" + (f" ({d5:+.1f} in 5 sessions)" if d5 is not None else ""))
        if snap.get("spy_vs_200d") is not None: bits.append(f"SPY {snap['spy_vs_200d']:+.1%} vs its 200d MA")
        if snap.get("breadth_pct") is not None: bits.append(f"breadth {snap['breadth_pct']:.0f}%")
        if snap.get("t10y2y") is not None:     bits.append(f"10Y-2Y {snap['t10y2y']:+.2f}")
        regime_detail = f" ({', '.join(bits)})" if bits else ""
    else:
        regime_label = "unknown"
        regime_detail = " (snapshot pending — first run will populate)"
    from bot.config import CORE_SYMBOL, LLM_MAX_POSITION_PCT
    from bot import core
    from bot.llm.tools import earnings_blackout
    core_line = CORE_LINE_TEMPLATE.format(core=CORE_SYMBOL) if core.enabled() else ""
    blackout = ", ".join(f"{t} (reports {d[5:]})" for t, d in sorted(earnings_blackout().items()))
    appetite = appetite_profile()
    prelude = PRELUDE_TEMPLATE.format(
        date_iso=now.date().isoformat(),
        now_iso=now.isoformat(timespec="seconds"),
        dry_run=str(settings.dry_run).lower(),
        budget_remaining=budget_remaining_usd,
        regime_label=regime_label,
        regime_detail=regime_detail,
        appetite_label=appetite["label"],
        appetite_level=appetite["level"],
        appetite_pct=LLM_MAX_POSITION_PCT * appetite["position_pct_mult"],
        appetite_new_names=appetite["max_new_per_day"],
        appetite_trail=appetite["trailing_stop_pct"],
        appetite_cut=appetite["midday_cut_pct"],
        appetite_picks=appetite["picks_max_pct"],
        appetite_stance=appetite["stance"],
        blackout=blackout or "none on the calendar.",
        core_line=core_line,
    )
    strategy_text = memory.read("strategy")
    strategy_block = STRATEGY_BLOCK_TEMPLATE.format(strategy_text=strategy_text)
    strategy_msg: dict[str, Any] = {"type": "text", "text": strategy_block}
    if provider == "anthropic":
        strategy_msg["cache_control"] = {"type": "ephemeral"}
    return [
        {"type": "text", "text": prelude},
        strategy_msg,
    ]


def _rulebook_breaches() -> str:
    """Midday is the only sell window, so it is the one routine that can act
    on the drift audit. The audit flagged AGG (bond ETF, 122 days held) every
    day for two weeks in Oct–Nov 2026 and nothing read it."""
    try:
        from bot import intel
        rows = [f"- {', '.join(c['symbols'])}: {c['title']} ({c['detail']})"
                for c in intel.drift()["checks"] if c["status"] == "breach" and c["symbols"]]
    except Exception:  # the audit must never cost the midday risk scan
        return ""
    if not rows:
        return ""
    return ("\nRulebook audit: these holdings breach strategy.md today.\n" + "\n".join(rows) +
            "\nFor each one, either place_sell(symbol, 'all', reason naming the rule) or\n"
            "log_decision(symbol, 'hold', reason) with the thesis that still justifies it.\n")


def user_prompt_for(routine: str) -> str:
    if routine not in ROUTINE_PROMPTS:
        raise KeyError(f"unknown routine: {routine}")
    prompt = ROUTINE_PROMPTS[routine]
    if routine == "midday":
        # Appetite dial scales the midday stop-loss threshold (5%–10%).
        # str.replace, not .format — the other prompts contain literal braces.
        cut = appetite_profile()["midday_cut_pct"]
        prompt = prompt.replace("MIDDAY_CUT_PCT", f"{cut:.0%}") + _rulebook_breaches()
    if routine == "flash":
        prompt = prompt.replace("TRIGGER_TEXT", FLASH_TRIGGER.get())
    return prompt
