# Agentic desk + cinematic terminal — design & build contract

Date: 2026-10-14 · Branch `feat/agentic-cinematic` · Research: `docs/research/2026-10-13-platform-teardown.md`

## What the user asked for, and decided

Reverse-engineer the best of Bloomberg, Robinhood (2026 agentic trading), thinkorswim and peers into
the bot and the CROMAZ Terminal, and make the terminal cinematic. Decisions (2026-10-13/14):

| Question | Decision |
|---|---|
| Visual direction | **Cinematic layer** on the dense terminal. Data-first contract stays; motion must carry meaning. |
| Scope | **All four bundles**: A agent control, B Loops + alerts, C intelligence, D research lab — plus E motion. |
| Routine orders | **AUTO by default**, per-routine opt-in APPROVE queue (execute, midday). Proposals expire at the 16:00 ET close. |
| Loops | Per-Loop AUTO / APPROVE chosen at sign-off, **default APPROVE**. Loop orders only in regular hours. |
| Notifications | **Browser Notifications API + opt-in sound cues.** No external services. |
| PAUSE | Blocks every autonomous broker mutation (routines, Loops). Does NOT block: the user's Desk/ticket trades, approving a proposal, the 5-min protective synthetic stop. |

Invariant: `bot/llm/tools.py` stays the trust boundary. Nothing added here relaxes a cap; queueing and
review stop *before* the first broker mutation; approval re-runs the full handler on a fresh snapshot.

## Foundation (built first, by the lead — do not rewrite)

* `bot/db.py`: `AgentEvent` (`agent_events`), `Proposal` (`proposals`), `Rule` (`rules`), `Trade.sleeve`,
  `LLMRun.transcript`.
* `bot/control.py`: PAUSE + approval modes in `bot_settings`; contextvars via
  `control.acting_as(source, queue=None, bypass=False, review=False)`; `current_source()`,
  `is_agent_source()`, `wants_queue()`, `sleeve()`, `state()`.
  Sources: routine names, `loop:<id>`, `proposal:<id>`, `desk`, `user`, `mcp`, `sync`, `system`.
* `bot/events.py`: `record(kind, source, title, *, symbol, detail, severity 0-3, payload, ref)`,
  `recent(since_id, limit, kinds, symbol)`, `as_dict`. **Every new feature logs through this.**
  Kinds: proposal approved declined expired order checked alert loop pause resume mode run_start
  run_end drift brief error.
* `bot/proposals.py`: `queue / approve / decline / expire_stale / list_ / get / pending_count`.
* `bot/llm/tools.py`: `_guard_pause`, review/queue gate in `place_buy`/`place_sell` (before the
  pre-cancel), `review_buy`, `review_sell`, `log_decision` tools, sleeve tagging, order events,
  `flash` routine (= premarket's research toolbox, never trades).
* `bot/llm/runner.py`: runs inside `control.acting_as(routine)`; writes `LLMRun.transcript`
  (`[{i, turn, kind: text|tool, at, name?, args?, ok?, ms?, result?|error?|text?}]`) and
  `run_start`/`run_end` events.
* `bot/routines/flash.py`: `run(trigger: str) -> run_id` (sets `prompts.FLASH_TRIGGER`).
* `bot/main.py`: `_agent_tick()` after every 5-min sync → `proposals.expire_stale()` then
  `rules.evaluate_all()`; daily `drift_audit` job 16:20 ET → `intel.record_drift_events()`.
* `api/agentic.py` (`/agent/*`), plus routers `api/rules_api.py`, `api/intel_api.py`,
  `api/lab_api.py` already mounted in `api/main.py`.
* Desk: `chat_tools._build()` extends with `tools()` from `chat_tools_agent|rules|intel|lab`.
* `/terminal/wire` now includes agent events as `{type:"agent", kind, source, tone: info|warn|alert,
  ticker, text, detail, event_id}`.
* Dashboard: `components/motion/MotionLayer.tsx` and `components/agent/AgentLayer.tsx` mounted in
  `app/layout.tsx`.

## API contract (all JSON; datetimes ISO-8601 with offset)

### A · `/agent` (built)
* `GET /agent/state` → `{paused, modes:{execute,midday}, pending, last_event_id}`
* `POST /agent/pause {paused, reason?}` · `POST /agent/mode {routine, mode}` → `{paused, modes}`
* `GET /agent/events?since=&limit=&kinds=a,b&symbol=` → `{events:[Event]}` newest first.
  `Event = {id, at, kind, source, severity, symbol, title, detail, payload, ref}`
* `GET /agent/proposals?status=` → `{proposals:[Proposal], paused, modes}`
  `Proposal = {id, created_at, expires_at, decided_at, source, side, symbol, args, thesis, review, status, result, error}`
  buy `review` = `{symbol, side, notional_usd, est_price, est_qty, is_new_name, max_position_pct, max_notional,
  post_position_pct, post_gross_exposure_pct, post_cash_reserve_pct, post_sector_exposure_pct, trail_pct,
  stop_price, cut_pct, cut_price, pnl_at_stop, pnl_at_cut, pnl_at_plus10, pnl_at_plus20, equity, regime,
  appetite, market_open, paused}`; sell `review` = `{symbol, side, qty, of_qty, est_price, est_proceeds,
  avg_cost, pnl_usd, pnl_pct, post_cash_pct, market_open, paused}`.
* `POST /agent/proposals/{id}/approve` → `{proposal, result}` (400 `{detail}` when caps refuse)
* `POST /agent/proposals/{id}/decline {reason?}` → `Proposal`
* `POST /agent/review {side, symbol, notional_usd?|qty?}` → review dict + `{ok:true,status:"would_place"}`
  or `{ok:false, status:"blocked", blocked_by, symbol, paused}`

### B · `/rules`
* `GET /rules?status=` → `{rules:[RuleOut]}`; `RuleOut` = all `Rule` columns + `describe` (plain English).
* `POST /rules` body `{kind: alert|loop|brief, name, condition, action?, mode?, severity?, cooldown_min?, once?, source_text?}` → `RuleOut` (400 on invalid DSL)
* `POST /rules/{id}/status {status: active|paused|deleted}` → `RuleOut`
* `POST /rules/{id}/test` → `{met, state, describe}` (evaluates now, fires nothing)
* `GET /rules/log?limit=` → `{events:[Event]}` (kinds alert, loop, brief, checked from `loop:*`/`alert:*`)
* `GET /rules/metrics` → `{metrics:[{id, label, scope: symbol|portfolio, unit, example}] , ops:[...]}`

**Condition DSL** — `{"all":[Clause...]}` and/or `{"any":[Clause...]}` (both present = all AND any).
`Clause = {"metric": str, "symbol"?: str, "op": "<"|"<="|">"|">="|"=="|"!="|"crosses_above"|"crosses_below", "value": number|string}`.
Symbol metrics: `price`, `day_change_pct`, `pnl_pct` (held), `from_peak_pct` (held, ≤0), `weight_pct` (held),
`rsi14`, `sma50_gap_pct`, `sma200_gap_pct`, `sentiment_24h` (mean VADER), `news_count_24h`,
`politician_buys_7d`, `earnings_in_days`. Portfolio metrics: `vix`, `spy_day_change_pct`, `regime`
(string), `equity_day_change_pct`, `cash_pct`. Percent metrics are **percent points** (−7 = −7%).
`crosses_*` compare with the value stored in `Rule.last_state`.

**Action** — loop: `{"side":"buy","symbol","notional_usd","thesis"?}` / `{"side":"sell","symbol","qty"|"all","reason"?}`
(thesis/reason auto-built ≥120 chars from the rule when missing); brief: `{"brief": true}`; alert: none.
Evaluator: every 5 min after the sync; loops act only when the market is open; AUTO loops call
`tools._h_place_*` inside `control.acting_as(f"loop:{id}", queue=False)`, APPROVE loops with `queue=True`;
brief rules start `bot.routines.flash.run(trigger)` in a daemon thread (cooldown ≥ 60 min);
`once` → status `done` after firing. Every fire = one event (kind alert|loop|brief); a loop whose
condition is met but whose order the caps refuse = `checked` event with the refusal.

### C · `/intel`
* `GET /intel/digest` → `{as_of, equity, day_pnl, day_pnl_pct, spy_day_pct, vs_spy_pts, top_driver:{symbol,pnl_usd,pct}|null, top_mover:{symbol,day_pct}|null, upcoming:[{symbol,date,time_of_day,days}], inception:{bot_pct, spy_pct, alpha_pts}|null, headline, bullets:[str]}`
* `GET /intel/attribution?days=30` → `{window_days, totals:{pnl, return_pct, spy_return_pct}, by_sector:[{sector, weight, return_pct, bench_symbol, bench_return_pct, allocation, selection, total}], by_source:[{source, trades, realized_pnl, win_rate}], by_sleeve:[{sleeve, trades, realized_pnl, unrealized_pnl}]}`
* `GET /intel/drift` → `{as_of, checks:[{id, title, status: ok|watch|breach, severity, detail, symbols:[str]}]}`
* `GET /intel/timeline?days=21` → `{lanes:[{id,label}], items:[{lane, at, title, symbol?, severity, detail?}]}` lanes: `earnings`, `macro` (FOMC/CPI/jobs — static 2026-27 calendar in code), `routines` (from `bot/schedule.py`), `filings` (politician/13F signals), `rules` (fires).
* `POST /intel/screen {filters:[{metric, op, value}], rank_by?:[{metric, weight, direction: high|low}], limit?, universe?: "full"|"held"}` → `{filters_used, results:[{symbol, name, sector, score, price, day_pct, ret_20d, rsi14, sentiment, politician_buys, earnings_in_days, reasons:[str]}]}` — same metric ids as the rule DSL.

### D · `/lab`
* `GET /lab/runs?limit=` → `{runs:[{id, routine, started_at, finished_at, status, tool_calls, has_transcript}]}`
* `GET /lab/runs/{id}/replay` → `{run, steps:[Step], trades:[...], book_before:{equity, cash, positions}, outcomes:[{symbol, side, price_then, price_now, change_pct, days}]}` (steps fall back to `tool_trace` when no transcript)
* `POST /lab/backtest {strategy, start?, end?, symbols?, capital?}` strategy types: `buy_hold`, `sma_cross{fast,slow}`, `rsi_reversion{buy_below,sell_above}`, `politician_follow{hold_days,min_amount}`, `rule{condition}` (daily-data subset of the DSL) → `{equity_curve:[{date, equity, benchmark}], stats:{total_return_pct, cagr_pct, max_drawdown_pct, sharpe, win_rate, trades, expectancy_pct, spy_return_pct}, trades:[{symbol, entry_date, exit_date, return_pct}]}`
* `GET /lab/sleeves` → `{sleeves:[{sleeve, trades, buys, sells, realized_pnl, unrealized_pnl, open_lots, curve:[{date, value}]}]}` (FIFO lots; a sell realizes P/L to the lot's buying sleeve)
* MCP: `python -m bot.mcp_server` (stdio JSON-RPC, no new deps): read tools + `review_trade` + `propose_trade` (always queues with source `mcp`; never executes).

## Desk tools (names are a contract — the dashboard's tool→family map uses them)

agent: `get_agent_activity`, `list_proposals`, `approve_proposal`*, `decline_proposal`*, `set_agent_pause`*,
`set_approval_mode`*, `review_trade` · rules: `create_alert`*, `create_loop`*, `create_brief_trigger`*,
`list_rules`, `set_rule_status`*, `test_rule` · intel: `get_digest`, `get_attribution`, `get_drift_report`,
`get_timeline`, `screen_stocks` · lab: `replay_run`, `run_backtest`, `get_sleeves` (* = confirm-gated write).
Rule creation cards show the compiled DSL in plain English — the user signs off on the fixed rule.

## E · Cinematic layer (motion contract)

Motion carries meaning or it doesn't ship. Rules added to `dashboard/design/TERMINAL.md`:
1. Animate values, never layout (Bloomberg stability). No confetti, ever — celebrate system milestones only.
2. Rolling digits for equity / P&L / KPI heroes; two-phase tick flash (≈450 ms flash, ≈900 ms fade).
3. Charts draw on at first paint and on symbol/range change; panel header sweep when fresh data lands.
4. Session aura (pre / open / after / overnight / closed) + P&L edge aura at ≤6% alpha; Focus dim while
   the Desk streams or a confirm/approval card is open.
5. Ambient WebGL backdrop (raw WebGL, no library): slow amber noise field + sparse drifting points,
   ≤4% visible contrast behind panels, paused on `document.hidden`, static under reduced motion.
6. Boot sequence once per browser session (≤1.8 s, any key skips, reads real status), market open/close
   bell title cards at 09:30 / 16:00 ET.
7. Agent events glow: `window` `CustomEvent("cromaz:agent-event", {detail: Event})` dispatched by
   AgentLayer for each new event; MotionLayer answers with an edge pulse colored by severity
   (cyan info, warn yellow, alert violet; never up/down green/red).
8. `prefers-reduced-motion` and the user's motion setting (`localStorage["cromaz_motion"]` =
   `full|calm|off`, default `full`) gate every JS animation, not just CSS.

## Ownership (parallel build — never edit a file you don't own)

| Area | Owner | Files |
|---|---|---|
| Foundation | lead | everything listed under Foundation, `tests/test_agent_control.py` |
| B rules | rules agent | `bot/rules.py`, `api/rules_api.py`, `bot/llm/chat_tools_rules.py`, `tests/test_rules.py` |
| C intel | intel agent | `bot/intel.py`, `api/intel_api.py`, `bot/llm/chat_tools_intel.py`, `tests/test_intel.py` |
| D lab | lab agent | `bot/lab.py`, `bot/mcp_server.py`, `api/lab_api.py`, `bot/llm/chat_tools_lab.py`, `tests/test_lab.py`, `docs/mcp.md` |
| E motion | motion agent | `app/globals.css`, `components/motion/**`, `components/term/ui.tsx`, `KpiStrip*`, `EquityGP*`, `TimeSeriesChart.tsx`, `design/TERMINAL.md` |
| F1 agent UI | agent-UI agent | `components/term/Shell.tsx`, `lib/api.ts`, `components/agent/**`, `app/agent/**`, `app/page.tsx`, `WirePanel.tsx`, `DeskActivity.tsx`, `ChatDock.tsx`, `ManualTradePanel*`, `e2e/agentic.spec.ts` |
| F2 intel+lab UI | intel-lab-UI agent | `lib/intelLab.ts`, `components/intel/**`, `components/lab/**`, `app/intel/**`, `app/lab/**` |

Shared, lead-owned: `bot/metrics.py` (`symbol_metrics`, `portfolio_metrics`, `catalog`, `closes`, `today_ny`)
— rules and the screener both import it; propose changes, don't fork it.

Window events (dashboard): `cromaz:agent-event` (AgentLayer → anyone, detail = Event),
`cromaz:bell` (MotionLayer → sound engine, detail `{kind:"open"|"close"}`). Focus mode:
`document.documentElement.dataset.focus = "1"` while the Desk streams or a confirm/approval card is
open (set by ChatDock / approval UI, styled by the motion layer). Motion setting key
`cromaz_motion`, sound key `cromaz_sound` (`on|off`, default off), notifications key `cromaz_notify`.
`MotionToggle` (from `components/motion/MotionToggle.tsx`) is placed in the TopBar by F1.

Backend agents may read anything, call foundation APIs, and must keep `pytest` green. Frontend agents
verify with `npx tsc --noEmit` and `npm run lint`; the lead does browser verification.
