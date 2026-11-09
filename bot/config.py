"""Central configuration loaded from .env."""
from __future__ import annotations

from pathlib import Path
from typing import List

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
# override=True so .env is the source of truth — without it, an empty var
# inherited from the launching shell (e.g. ANTHROPIC_API_KEY="" set at the
# OS level) would shadow the real value and silently break the LLM path.
load_dotenv(ROOT / ".env", override=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    alpaca_api_key: str = Field(..., alias="ALPACA_API_KEY")
    alpaca_api_secret: str = Field(..., alias="ALPACA_API_SECRET")
    alpaca_base_url: str = Field(
        "https://paper-api.alpaca.markets/v2", alias="ALPACA_BASE_URL"
    )
    dry_run: bool = Field(True, alias="DRY_RUN")
    db_path: str = Field("data/trading.db", alias="DB_PATH")
    log_level: str = Field("INFO", alias="LOG_LEVEL")
    sec_user_agent: str = Field(
        "alpaca-bot research contact@example.com", alias="SEC_USER_AGENT"
    )

    # ---------- LLM-era (Phase 1) ----------
    # Two backends are supported:
    #   - anthropic      → Claude Messages API (per-token billing)
    #   - codex_oauth    → OpenAI Codex via ChatGPT Plus OAuth (codex-auth lib,
    #                      $0/call under Plus subscription, ChatGPT-tier rate
    #                      limits apply, alpha library)
    # Codex backend is the live default after the 2026-05-20 cutover from
    # Anthropic (credit balance went to zero). Anthropic path is preserved
    # as a fallback — flip LLM_PROVIDER=anthropic if codex breaks.
    llm_provider: str = Field("codex_oauth", alias="LLM_PROVIDER")
    anthropic_api_key: str = Field("", alias="ANTHROPIC_API_KEY")
    llm_model: str = Field("claude-opus-5-5", alias="LLM_MODEL")
    llm_model_codex: str = Field("gpt-5.5", alias="LLM_MODEL_CODEX")
    llm_daily_usd_budget: float = Field(5.00, alias="LLM_DAILY_USD_BUDGET")
    # Feature flag — set to true only after Phase 5 cutover. Until then,
    # routine code can exist and be unit-tested without ever firing on cron.
    llm_routines_enabled: bool = Field(False, alias="LLM_ROUTINES_ENABLED")
    # Test-only: reschedule every routine to fire 30s apart at startup for
    # end-to-end smoke runs. Ignored in production (never committed as true).
    schedule_debug_fast: bool = Field(False, alias="SCHEDULE_DEBUG_FAST")

    # ---------- Gemini (dashboard aesthetics ONLY) ----------
    # Google AI Studio key for bot/llm/gemini_client.py — reserved for
    # visual-asset generation (e.g. dashboard imagery). Explicitly NOT used
    # by any trading routine or LLM tool; trading runs through the runner's
    # configured backend (Codex OAuth / Anthropic).
    google_ai_api_key: str = Field("", alias="GOOGLE_AI_API_KEY")
    gemini_model: str = Field("gemini-2.5-flash", alias="GEMINI_MODEL")

    # Shared key the hosted dashboard (Vercel) sends as X-Api-Key through the
    # tunnel. Empty = proxied requests are refused; direct localhost is open.
    api_token: str = Field("", alias="API_TOKEN")

    # ---------- Dashboard chat agent ("the Desk") ----------
    # Local Ollama model behind the dashboard's chat drawer. Separate from the
    # routines' provider on purpose: $0, offline, and it never places an
    # order without a confirmation card. See bot/llm/chat_agent.py.
    ollama_url: str = Field("http://127.0.0.1:11434", alias="OLLAMA_URL")
    chat_model: str = Field("qwen3.8:27b", alias="CHAT_MODEL")
    # 48k fits the RTX 5090 alongside the 17 GB model (~25 GB total). The
    # fixed overhead is ~5k tokens (system prompt + 30 tool schemas) and the
    # rebalance-plan turn alone ran 15.7k prompt + 12.5k thinking/output
    # (28k) on 2026-09-14; the old 24k window went silent
    # (done_reason=length). Ollama reloads the model (~20 s) whenever another
    # app requests it with a different num_ctx — keep other local apps
    # (JobPilot) on the same number to avoid ping-pong.
    chat_num_ctx: int = Field(49152, alias="CHAT_NUM_CTX")


settings = Settings()


# ---------- Strategy constants ----------
# Expanded universe — 92 equities covering all 11 GICS sectors + broad-market
# ETFs, plus 8 bond ETFs for fixed-income exposure. 100 tickers total.
EQUITY_UNIVERSE: List[str] = [
    # Tech / comms (incl. semis, software, platforms)
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AMZN", "NFLX", "AVGO", "CRM", "ADBE",
    "ORCL", "AMD", "INTC", "CSCO", "QCOM", "TXN", "IBM",
    "AMAT", "LRCX", "MU", "KLAC",                 # semiconductor-equipment + memory
    "NOW", "PANW", "CRWD", "SNOW", "UBER",        # modern software + platforms
    # Consumer (staples + discretionary + travel)
    "TSLA", "WMT", "HD", "NKE", "COST", "SBUX", "MCD", "PG", "KO", "PEP", "DIS",
    "LOW", "TGT", "BKNG",
    # Financials
    "JPM", "BAC", "WFC", "GS", "MS", "BRK.B", "V", "MA", "AXP", "BLK", "SCHW",
    "C", "PNC", "USB",
    # Healthcare
    "UNH", "JNJ", "LLY", "PFE", "MRK", "ABBV", "TMO", "ABT", "DHR",
    "BMY", "CI", "ELV",
    # Industrials (incl. defense)
    "CAT", "BA", "GE", "HON", "UPS", "UNP",
    "DE", "LMT", "RTX",
    # Energy
    "XOM", "CVX", "COP",
    "SLB",
    # Materials
    "LIN", "SHW",
    "APD",
    # Real estate (incl. data centers / towers)
    "PLD", "AMT",
    "EQIX",
    # Utilities
    "NEE", "DUK",
    "SO", "D",
    # Broad market ETFs
    "SPY", "QQQ", "DIA", "IWM", "VTI",
]

FIXED_INCOME_UNIVERSE: List[str] = [
    "AGG",  # US aggregate bond
    "BND",  # Total bond market
    "TLT",  # 20+ year treasuries
    "IEF",  # 7-10 year treasuries
    "SHY",  # 1-3 year treasuries
    "LQD",  # Investment-grade corporates
    "HYG",  # High yield corporates
    "TIP",  # TIPS
]

# Rough GICS-lite sector map for diversification guards.
SECTOR_MAP: dict[str, str] = {
    **{t: "Tech" for t in [
        "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AMZN", "NFLX",
        "AVGO", "CRM", "ADBE", "ORCL", "AMD", "INTC", "CSCO",
        "QCOM", "TXN", "IBM",
        "AMAT", "LRCX", "MU", "KLAC",
        "NOW", "PANW", "CRWD", "SNOW", "UBER",
    ]},
    **{t: "Consumer" for t in [
        "TSLA", "WMT", "HD", "NKE", "COST", "SBUX", "MCD",
        "PG", "KO", "PEP", "DIS",
        "LOW", "TGT", "BKNG",
    ]},
    **{t: "Financials" for t in [
        "JPM", "BAC", "WFC", "GS", "MS", "BRK.B", "V",
        "MA", "AXP", "BLK", "SCHW",
        "C", "PNC", "USB",
    ]},
    **{t: "Healthcare" for t in [
        "UNH", "JNJ", "LLY", "PFE", "MRK", "ABBV", "TMO", "ABT", "DHR",
        "BMY", "CI", "ELV",
    ]},
    **{t: "Industrials" for t in ["CAT", "BA", "GE", "HON", "UPS", "UNP", "DE", "LMT", "RTX"]},
    **{t: "Energy" for t in ["XOM", "CVX", "COP", "SLB"]},
    **{t: "Materials" for t in ["LIN", "SHW", "APD"]},
    **{t: "RealEstate" for t in ["PLD", "AMT", "EQIX"]},
    **{t: "Utilities" for t in ["NEE", "DUK", "SO", "D"]},
    **{t: "BroadETF" for t in ["SPY", "QQQ", "DIA", "IWM", "VTI"]},
    **{t: "FixedIncome" for t in FIXED_INCOME_UNIVERSE},
}

FULL_UNIVERSE: List[str] = EQUITY_UNIVERSE + FIXED_INCOME_UNIVERSE

# Monitor-only instruments: priced daily alongside the universe so the
# dashboard's cross-asset monitor can show sectors, global equity, FX,
# commodities and crypto. They are not in FULL_UNIVERSE (so no signal job,
# breadth calc or heatmap includes them) and deliberately absent from
# TICKER_NAMES so the news ticker extractor never tags "gold" or "dollar"
# headlines with these symbols. NOTE: place_buy does not restrict symbols to
# FULL_UNIVERSE, so the LLM *could* buy one of these if it chose to.
MONITOR_EXTRA: dict[str, tuple[str, str]] = {
    # ticker: (group, display name)
    "XLK": ("Sectors", "Technology"),
    "XLF": ("Sectors", "Financials"),
    "XLV": ("Sectors", "Health Care"),
    "XLY": ("Sectors", "Cons. Discretionary"),
    "XLP": ("Sectors", "Cons. Staples"),
    "XLI": ("Sectors", "Industrials"),
    "XLE": ("Sectors", "Energy"),
    "XLB": ("Sectors", "Materials"),
    "XLU": ("Sectors", "Utilities"),
    "XLRE": ("Sectors", "Real Estate"),
    "XLC": ("Sectors", "Communication"),
    "EFA": ("Global", "Developed ex-US"),
    "EEM": ("Global", "Emerging Mkts"),
    "EWJ": ("Global", "Japan"),
    "FXI": ("Global", "China Large-Cap"),
    "EWG": ("Global", "Germany"),
    "UUP": ("FX", "US Dollar Index"),
    "FXE": ("FX", "Euro"),
    "FXY": ("FX", "Japanese Yen"),
    "FXB": ("FX", "British Pound"),
    "GLD": ("Commodities", "Gold"),
    "SLV": ("Commodities", "Silver"),
    "USO": ("Commodities", "WTI Crude"),
    "UNG": ("Commodities", "Natural Gas"),
    "CPER": ("Commodities", "Copper"),
    "DBA": ("Commodities", "Agriculture"),
    "IBIT": ("Crypto", "Bitcoin"),
    "ETHA": ("Crypto", "Ether"),
}

# Human-readable names used by the ticker extractor.
TICKER_NAMES: dict[str, List[str]] = {
    "AAPL": ["Apple"],
    "MSFT": ["Microsoft"],
    "NVDA": ["Nvidia", "NVIDIA"],
    "GOOGL": ["Alphabet", "Google"],
    "META": ["Meta", "Facebook"],
    "AMZN": ["Amazon"],
    "NFLX": ["Netflix"],
    "AVGO": ["Broadcom"],
    "CRM": ["Salesforce"],
    "ADBE": ["Adobe"],
    "ORCL": ["Oracle"],
    "AMD": ["AMD", "Advanced Micro Devices"],
    "INTC": ["Intel"],
    "CSCO": ["Cisco"],
    "QCOM": ["Qualcomm"],
    "TXN": ["Texas Instruments"],
    "IBM": ["IBM"],
    "TSLA": ["Tesla"],
    "WMT": ["Walmart"],
    "HD": ["Home Depot"],
    "NKE": ["Nike"],
    "COST": ["Costco"],
    "SBUX": ["Starbucks"],
    "MCD": ["McDonald's", "McDonalds"],
    "PG": ["Procter & Gamble", "Procter and Gamble"],
    "KO": ["Coca-Cola", "Coca Cola"],
    "PEP": ["PepsiCo", "Pepsi"],
    "DIS": ["Disney"],
    "JPM": ["JPMorgan", "JP Morgan"],
    "BAC": ["Bank of America"],
    "WFC": ["Wells Fargo"],
    "GS": ["Goldman Sachs"],
    "MS": ["Morgan Stanley"],
    "BRK.B": ["Berkshire Hathaway", "Berkshire"],
    "V": ["Visa"],
    "MA": ["Mastercard"],
    "AXP": ["American Express"],
    "BLK": ["BlackRock"],
    "SCHW": ["Charles Schwab", "Schwab"],
    "UNH": ["UnitedHealth"],
    "JNJ": ["Johnson & Johnson"],
    "LLY": ["Eli Lilly", "Lilly"],
    "PFE": ["Pfizer"],
    "MRK": ["Merck"],
    "ABBV": ["AbbVie"],
    "TMO": ["Thermo Fisher"],
    "ABT": ["Abbott"],
    "DHR": ["Danaher"],
    "CAT": ["Caterpillar"],
    "BA": ["Boeing"],
    "GE": ["General Electric"],
    "HON": ["Honeywell"],
    "UPS": ["UPS", "United Parcel"],
    "UNP": ["Union Pacific"],
    "XOM": ["ExxonMobil", "Exxon"],
    "CVX": ["Chevron"],
    "COP": ["ConocoPhillips"],
    "LIN": ["Linde"],
    "SHW": ["Sherwin-Williams"],
    "PLD": ["Prologis"],
    "AMT": ["American Tower"],
    "NEE": ["NextEra"],
    "DUK": ["Duke Energy"],
    "SPY": ["S&P 500", "SP 500", "SPY"],
    "QQQ": ["Nasdaq 100", "QQQ"],
    "DIA": ["Dow Jones", "DIA"],
    "IWM": ["Russell 2000", "IWM"],
    "VTI": ["Total Stock Market", "VTI"],
    "AGG": ["AGG"],
    "BND": ["BND"],
    "TLT": ["20 Year Treasury", "TLT"],
    "IEF": ["IEF"],
    "SHY": ["SHY"],
    "LQD": ["LQD"],
    "HYG": ["HYG"],
    "TIP": ["TIPS"],
    # Added in universe expansion
    "AMAT": ["Applied Materials"],
    "LRCX": ["Lam Research"],
    "MU": ["Micron"],
    "KLAC": ["KLA Corp", "KLA"],
    "NOW": ["ServiceNow"],
    "PANW": ["Palo Alto Networks", "Palo Alto"],
    "CRWD": ["CrowdStrike"],
    "SNOW": ["Snowflake"],
    "UBER": ["Uber"],
    "LOW": ["Lowe's", "Lowes"],
    "TGT": ["Target"],
    "BKNG": ["Booking", "Booking Holdings", "Booking.com"],
    "C": ["Citigroup", "Citi"],
    "PNC": ["PNC Financial", "PNC Bank"],
    "USB": ["U.S. Bancorp", "US Bancorp"],
    "BMY": ["Bristol-Myers", "Bristol Myers"],
    "CI": ["Cigna"],
    "ELV": ["Elevance", "Anthem"],
    "DE": ["Deere", "John Deere"],
    "LMT": ["Lockheed Martin", "Lockheed"],
    "RTX": ["RTX", "Raytheon"],
    "SLB": ["Schlumberger", "SLB"],
    "APD": ["Air Products"],
    "EQIX": ["Equinix"],
    "SO": ["Southern Company"],
    "D": ["Dominion Energy"],
}


# ---------- Portfolio / risk parameters ----------
MAX_POSITIONS = 30
MAX_POSITION_PCT = 0.05          # hard cap on any single position at entry
REBALANCE_TRIM_PCT = 0.08        # rebalance if a position grows past 8%
MAX_SECTOR_PCT = 0.25            # diversification cap per sector
FIXED_INCOME_FLOOR = 0.10        # minimum bond allocation
FIXED_INCOME_CEIL = 0.15         # target upper bound
CASH_RESERVE_PCT = 0.08          # keep ~8% cash to deploy on drawdowns
TRAILING_STOP_PCT = 0.07         # 7% trailing stop
DIP_ADD_DRAWDOWN = 0.25          # add to a winning thesis if it drops 25% from cost
DIP_ADD_BOOST = 0.50             # size of the add (as a fraction of current position)

# Composite score thresholds
OPEN_SCORE_THRESHOLD = 1.0
CLOSE_SCORE_THRESHOLD = -1.0


# ---------- LLM-era trading caps (Phase 1) ----------
# The tool layer enforces these — see bot/llm/tools.py. Keeping them here so
# memory/strategy.md's "caps you can't evade" list stays in sync with code.
LLM_MAX_POSITION_PCT = 0.05        # 5% of equity per new position at entry
LLM_MAX_POSITIONS = 25             # hard cap on concurrent holdings
LLM_MAX_GROSS_EXPOSURE_PCT = 0.90  # no margin/leverage; leave room for exits and slippage
LLM_MIN_CASH_RESERVE_PCT = 0.08     # preserve dry powder even when buying power is higher
LLM_MAX_SECTOR_EXPOSURE_PCT = 0.25  # cap correlated exposure, including broad ETFs as a sleeve
LLM_TRAILING_STOP_PCT = 0.10       # 10% trailing stop attached to every buy
LLM_MIDDAY_STOP_LOSS_PCT = 0.07    # midday routine force-closes names down this much from avg cost
LLM_WASH_TRADE_LOOKBACK_DAYS = 3   # refuse opposite-side trade on same symbol within this window
LLM_TRAILING_STOP_MIN = 0.03       # set_trailing_stop refuses anything outside [MIN, MAX]
LLM_TRAILING_STOP_MAX = 0.25
LLM_MIN_THESIS_CHARS = 120         # every buy/sell requires a structured 5-field thesis (was 20, raised 2026-05-07 after audit found 0/178 decisions had a thesis ≥80 chars; rubric in memory/playbook.md §1)
LLM_MAX_TOOL_ITERATIONS = 20       # runner halts a routine after this many tool calls

# --- Lessons from week 1 of quant trading (2026-04-20 to 2026-04-24) ---
# - 579 trades / week on a $50k account = 20x portfolio turnover — way too
#   noisy. Cap fresh names per day so theses get time to play out.
# - Three tickers got 100% of action because of contradictory rules on AGG.
#   Bond ETFs are now opt-in via thesis only (no automatic floor).
# - 44% of orders were rejected by Alpaca's wash-trade detector. Pre-cancel
#   any open opposite-side order on the same symbol before submitting.
LLM_MAX_NEW_POSITIONS_PER_DAY = 2  # cap on fresh-ticker buys per day

# ---------- Core sleeve (bot/core.py) ----------
# Jun–Oct 2026 the book averaged 60–70% cash (the LLM only buys named
# catalysts), so it captured about a third of SPY's moves: 60d to 2026-10-16
# bot −2.4% vs SPY +3.4%. The core parks whatever the picks don't use in the
# benchmark; picks fund themselves by selling core (bot/core.py:fund).
# Toggle at runtime with bot_settings key "core_sleeve_enabled" ("0" = off).
CORE_SYMBOL = "SPY"
CORE_TARGET_INVESTED_PCT = 0.88  # core + picks; under the 90% gross cap, above the 8% cash floor
CORE_RISK_OFF_MULT = 0.5         # risk_off regime halves the core's target
CORE_DEADBAND_PCT = 0.01         # skip core trades smaller than 1% of equity
CORE_DEPLOYED_ON = "2026-10-19"  # first session of core + quant; perf stats measure from here too

# ---------- Risk-appetite dial (dashboard-steered) ----------
# The dashboard exposes a 5-stop meter (-2 defensive … +2 aggressive) stored
# in the bot_settings table. The tool layer reads it fresh per order and
# scales the *soft* caps below. NOT scaled by the dial (hard invariants):
# gross exposure 90%, cash floor 8%, sector 25%, 25-position count, wash
# window, earnings blackout, thesis minimum. risk_off regime still composes
# on top (halves size, clamps fresh names to 1/day) — the dial can't
# override the regime brake.
# picks_max_pct: the most of equity all non-core holdings (held + unfilled
# buys + the new order) may reach; the rest stays in the SPY core. LLM picks
# show no edge vs SPY (signal_study llm_buys 20d t=0.5) and lost ≈$3.5k from
# the 2026-06-02 peak to 10-26 while SPY rose 0.8%; at +2 they displaced the
# core from 35% to 13% of equity in five sessions. Raise only once the event
# study turns significant.
LLM_RISK_APPETITE_PROFILES: dict[int, dict] = {
    -2: {"label": "defensive",  "position_pct_mult": 0.50, "max_new_per_day": 1,
         "trailing_stop_pct": 0.07, "midday_cut_pct": 0.05, "picks_max_pct": 0.20,
         "stance": ("Preserve capital. Pass on marginal ideas, prefer trimming "
                    "losers, and only exceptional setups deserve new money.")},
    -1: {"label": "cautious",   "position_pct_mult": 0.75, "max_new_per_day": 1,
         "trailing_stop_pct": 0.08, "midday_cut_pct": 0.06, "picks_max_pct": 0.30,
         "stance": ("Lean conservative: fewer, higher-conviction names; cut "
                    "losers early and skip speculative catalysts.")},
     0: {"label": "neutral",    "position_pct_mult": 1.00, "max_new_per_day": 2,
         "trailing_stop_pct": 0.10, "midday_cut_pct": 0.07, "picks_max_pct": 0.40,
         "stance": "Standard playbook discipline applies."},
     1: {"label": "assertive",  "position_pct_mult": 1.30, "max_new_per_day": 3,
         "trailing_stop_pct": 0.12, "midday_cut_pct": 0.09, "picks_max_pct": 0.50,
         "stance": ("Lean aggressive: take good setups at full size and use "
                    "the daily fresh-name budget when theses are independent.")},
     2: {"label": "aggressive", "position_pct_mult": 1.60, "max_new_per_day": 4,
         "trailing_stop_pct": 0.14, "midday_cut_pct": 0.10, "picks_max_pct": 0.60,
         "stance": ("Maximize participation: use the full name budget and size "
                    "caps on your best ideas; momentum and catalyst trades "
                    "encouraged, accept higher volatility.")},
}
# Tool-result payload caps. Lowered 2026-05-07 after 3 consecutive premarket
# 429 RateLimitError failures (May 4/5/6) — premarket eats most of the 30k
# input-tokens/minute budget on news payloads.
LLM_MAX_TOOL_RESULT_NEWS = 5       # was 8 — tool layer trims get_recent_news to this many items
LLM_MAX_TOOL_RESULT_SIGNALS = 6    # was 10 — similarly for get_recent_signals

# Client-side web_search (Google News RSS) — the fallback registered when the
# provider has no native server-side search (codex_oauth). Free, so no USD
# cost; these caps bound token bloat and runaway search loops. Enforced in
# bot/llm/tools.py, never in prompts.
LLM_MAX_TOOL_RESULT_WEB = 6          # headlines returned per web_search call
LLM_WEB_SEARCH_DAILY_CAP = 12        # successful searches per UTC day (process-local)
LLM_WEB_SEARCH_TIMEOUT_SECONDS = 12  # HTTP timeout per search

# Routine-level retry after a transient provider failure (Codex "servers are
# currently overloaded", expired token, connection reset). The SDK's own
# retries span seconds; an overload lasts minutes. One re-run 10 min later
# has rescued nothing so far only because it didn't exist: Aug-11/12/13/27
# each lost a whole routine to a failure of this class.
# Oct-12/13: one 10-min retry wasn't enough — Codex stayed "overloaded" past
# it and both days lost execute (and Oct-12 premarket + midday). Back off
# instead: a 09:30 execute retries at ~09:40, ~09:55, ~10:20, all inside the
# session (place_buy refuses after the close anyway).
LLM_ROUTINE_RETRY_DELAYS_SECONDS = (600, 900, 1500)
LLM_ROUTINE_TRANSIENT_RETRIES = len(LLM_ROUTINE_RETRY_DELAYS_SECONDS)
# Backend for a routine's last retry — and at once on a quota error, which
# won't clear inside the retry window (2026-10-16 lost every routine to
# Codex usage_limit_reached). Local Ollama, $0; "" disables the fallback.
LLM_FALLBACK_PROVIDER = "ollama"

# read_memory tail cap (chars). research_log.md is append-only and had grown
# to 360 KB by 2026-07-06 — one read_memory('research_log') injected ~90k
# tokens, and because every subsequent turn re-sends the conversation, a
# 7-tool execute routine compounded to 514k input tokens. The tool layer now
# returns only the most recent LLM_MEMORY_READ_MAX_CHARS of any memory file
# (cut at a section boundary, with a truncation note). 24k chars ≈ 6k tokens
# ≈ the last ~2 weeks of research_log entries — plenty for every routine.
LLM_MEMORY_READ_MAX_CHARS = 24_000

# Throttle between Anthropic turns (seconds). Apr-21 smoke test failed with a
# 429 after 11 rapid tool-use turns — the org's tier-1 limit is 30k input
# tokens/minute and back-to-back turns burned through it. Bumped to 12s on
# 2026-05-07 after 3 consecutive premarket failures (the 6s gap wasn't
# enough once tool-result payloads grew past ~3k tokens). 12s gives <=5
# turns/min worst-case, comfortably under 30k/min for ~5k-token turns.
LLM_TURN_THROTTLE_SECONDS = 12     # was 6

# Anthropic path, Opus 5.5 (2026-09-22). Thinking is always on and counts
# toward max_tokens, so the old 4096 cap would truncate turns. 8000 keeps one
# turn inside the tier-1 Opus output-tokens/min allowance (8k); raise to
# 16000 once the org is tier 2+. A turn that still hits the cap fails the run
# instead of executing a possibly-truncated tool call.
LLM_MAX_OUTPUT_TOKENS = 8000

# Effort is Opus 5.5's thinking-depth dial (API default "medium", which beats
# Opus 5 at "high"). Money decisions and the weekly post-mortem get "high";
# premarket stays at "medium" because it's the heaviest routine and the one
# that runs into rate limits; close only logs P/L.
LLM_EFFORT_BY_ROUTINE = {
    "premarket": "medium",
    "execute": "high",
    "midday": "medium",
    "close": "low",
    "weekly_review": "high",
}

# Tighter iteration cap for premarket only — that routine is the heaviest
# (web_search + multiple news/signals fetches) and most prone to running
# itself into the rate limit. Other routines stick with LLM_MAX_TOOL_ITERATIONS.
LLM_PREMARKET_MAX_ITERATIONS = 12  # was 20 (default)

# Adaptive backoff on 429s inside one turn (exponential, capped). The SDK
# already does max_retries=8 internally but the retry budget is exhausted
# turn-after-turn. We add a wider sleep so the rate-limit window resets.
LLM_RATE_LIMIT_BACKOFF_BASE = 8    # seconds; sleep = base * 2**attempt
LLM_RATE_LIMIT_BACKOFF_MAX  = 90   # cap (seconds)
LLM_RATE_LIMIT_RETRIES      = 3

# Dashboard chat agent — tool-loop ceiling per user message and the
# read-timeout for one Ollama turn (a cold 27B load can take ~30s before
# the first token; a long think + tool turn can run minutes).
CHAT_MAX_STEPS = 12
CHAT_TURN_TIMEOUT_SECONDS = 600
CHAT_FETCH_PAGE_MAX_CHARS = 6000
# Context budget. One tool result is capped (memory files keep their tail),
# and once the transcript passes the budget the oldest tool outputs are
# stubbed so the window never fills: 60k chars ≈ 15k tokens, leaving the
# ~5k fixed overhead plus generation/thinking headroom inside a 32k window.
CHAT_TOOL_RESULT_MAX_CHARS = 8_000
CHAT_TRANSCRIPT_MAX_CHARS = 60_000

# Signal weights (see plan's composite_score formula)
WEIGHT_NEWS = 0.35
WEIGHT_POLITICIAN = 0.25
WEIGHT_INVESTOR = 0.20
WEIGHT_MOMENTUM = 0.15
WEIGHT_DIP_BONUS = 0.05

# Tracked 13F filers: one display name per filer CIK (zero-padded). Each CIK
# was checked against EDGAR's submissions JSON on 2026-10-07 to be the named
# manager with a live 13F-HR series (Q2-2026 filed). When a manager's 13F
# moves to a new reporting entity, point the name at the new CIK (e.g.
# Pershing Square → Pershing Square Inc., Greenlight → DME Capital); never
# list two names for one CIK — the same changes would be stored twice.
# Lookup: https://efts.sec.gov/LATEST/search-index?keysTyped=<name>
TRACKED_INVESTORS: dict[str, str] = {
    # Original 10
    "Berkshire Hathaway":       "0001067983",
    "Pershing Square":          "0002026053",  # Pershing Square Inc. (reports PSCM's book since Q2-2026)
    "Bridgewater":              "0001350694",
    "Renaissance Technologies": "0001037389",
    "ARK Investment":           "0001697748",
    "Third Point":              "0001040273",
    "Appaloosa":                "0001656456",
    "Greenlight Capital":       "0001489933",  # DME Capital Management (Einhorn; files since 2024)
    "Baupost Group":            "0001061768",
    # Expansion: macro / quant / multi-strat
    "Citadel Advisors":         "0001423053",
    "Millennium Management":    "0001273087",
    "Two Sigma Investments":    "0001179392",
    "D.E. Shaw":                "0001009207",
    "Tudor Investment":         "0000923093",
    "Point72 Asset Mgmt":       "0001603466",
    "Balyasny Asset Mgmt":      "0001218710",
    # Expansion: long/short equity + activist
    "Tiger Global Mgmt":        "0001167483",
    "Coatue Management":        "0001135730",
    "Lone Pine Capital":        "0001061165",
    "Viking Global Investors":  "0001103804",
    "Maverick Capital":         "0000934639",
    "Soros Fund Mgmt":          "0001029160",
    "Elliott Investment Mgmt":  "0001791786",
    "Icahn Capital":            "0000921669",
    # Expansion: famous specialists / tech
    "Whale Rock Capital":       "0001387322",
    "Greenoaks Capital":        "0001840735",  # GREENOAKS LLC
    "Stanley Druckenmiller":    "0001536411",  # Duquesne Family Office
}

# Per-investor conviction weight applied to 13F deltas. Default 1.0.
# Higher weight = signal counts more in the composite. Calibrated by track
# record + deal size (Berkshire's $5M flag is bigger conviction than a
# multi-strat's $5M rebalance).
INVESTOR_WEIGHTS: dict[str, float] = {
    "Berkshire Hathaway": 2.0,
    "Pershing Square": 1.6,
    "Stanley Druckenmiller": 1.6,
    "Soros Fund Mgmt": 1.5,
    "Elliott Investment Mgmt": 1.5,
    "Icahn Capital": 1.4,
    "Tiger Global Mgmt": 1.3,
    "Coatue Management": 1.3,
    "Lone Pine Capital": 1.3,
    "Viking Global Investors": 1.3,
    "Greenlight Capital": 1.3,
    "Third Point": 1.3,
    "Appaloosa": 1.3,
    "Baupost Group": 1.3,
    "ARK Investment": 1.0,
    "Bridgewater": 0.9,            # macro/risk-parity, not stock-picker
    "Renaissance Technologies": 0.8,  # high-frequency rebalance noise
    "Citadel Advisors": 0.8,       # multi-strat noise
    "Millennium Management": 0.8,
    "Two Sigma Investments": 0.8,
    "D.E. Shaw": 0.8,
    "Point72 Asset Mgmt": 0.8,
    "Balyasny Asset Mgmt": 0.8,
    "Tudor Investment": 1.0,
}

# Per-politician conviction weight. Pelosi/Tuberville have well-documented
# prescient calls (semis '21, defense '22-'24) — boost their signal.
# Default 1.0 (stored unweighted in DB; aggregator multiplies on read).
POLITICIAN_WEIGHTS: dict[str, float] = {
    "Nancy Pelosi":  2.0,
    "Paul Pelosi":   2.0,   # spousal trades count
    "Tommy Tuberville": 1.6,
    "Dan Crenshaw": 1.4,
    "Josh Gottheimer": 1.3,
    "Ro Khanna": 1.2,
    "Mark Green": 1.2,
    "Susan Wild": 1.2,
    "Michael McCaul": 1.2,
    "John Boozman": 1.2,
    "Sheldon Whitehouse": 1.2,
    "Pat Toomey": 1.2,
    "Garret Graves": 1.2,
}
