# QA + performance sweep — 2026-10-26

Scope: diagnose the recent losses from the DB, QA the money paths, look at
public quant/agent repos for ideas, port only what our own data or the
literature supports, test everything. Paper account; no guarantee of beating
the market anywhere below. Every change is framed by what was measured.

Bar used throughout: **SPY buy-and-hold over the same window**, judged on
total return and `bot/performance.py:risk_adjusted` (Sharpe, beta, IR).

## TL;DR

- The book peaked at **$55,504 on 2026-06-02** and closed 10-26 at
  **$51,869: −6.1% vs SPY +0.5%** (`risk_adjusted` since 06-02: Sharpe −2.77,
  beta 0.09, max drawdown −7.0% bottoming 10-23, information ratio −0.97).
- **Almost all of it is the LLM's stock picks:** about −$3.5k since 06-02.
  The SPY core lost about $40 in its one week of life. Cash drag cost little in this
  window, because SPY itself was only +0.8% from 06-02.
- **Since the deterministic layer went live (10-19):** −$747 (−1.4%) vs SPY
  −0.2%. Picks −$712; core −$35 (it tracked SPY as designed). At dial +2,
  though, the picks crowded the core out: 35% → 13% of equity in five
  sessions, as each new pick was funded by selling SPY.
- **Fixed six money-path bugs**, each with a test:
  - every fresh buy ignored the dial's trailing stop;
  - synthetic stops ran on after-hours prints;
  - a double-sell race at 14:15;
  - an agent could put a stop on the core;
  - `core.rebalance` crashed with no core position;
  - core buys used up a fresh-name slot.
- **Ported two evidence-backed changes and one honesty fix:**
  - earnings buy blackout 2 → 7 calendar days;
  - a dial-scaled **pick budget** that bounds how much of the book the
    unproven picks may displace;
  - the IC bench now reports its minimum detectable IC.
- **Rejected** (evidence below): changing the stop rules, new factors,
  vol-timing the core, and the RL / agent-debate frameworks.

## 1. Loss diagnosis

### Equity vs SPY

| Window | Bot | SPY | Gap | Notes |
|---|---|---|---|---|
| 04-20 → 10-26 (inception) | +4.9% | +8.0% | −3.1pp | early May ran +11% in two weeks (PANW +30%, quant-era holdings) |
| 06-02 peak → 10-26 | −6.5% (−$3,635) | +0.8% | −7.3pp | the drawdown the user noticed |
| 07-27 → 10-26 (≈90d) | −4.9% | +3.6% | −8.4pp | |
| 10-19 (core live) → 10-26 | −1.4% (−$758) | −0.2% | −1.3pp | worst week was 10-19 → 10-23: −2.36% vs −0.46% |

The loss is a slow bleed, not one event. 17 of the 21 weeks since June
lagged SPY or lost money. The bleed sped up in September and October:
LLM round trips closed −$663 in September and −$1,109 in October.

### Attribution (FIFO round trips, open lots marked to 10-26)

Window 06-02 → 10-26:

| Measure | Picks | Core (SPY, live since 10-19 only) |
|---|---|---|
| FIFO, filled rows only | −$2,702 | −$45 |
| FIFO incl. 332 April rows never reconciled off `submitted` | −$3,455 | −$35 |
| Equity identity | ≈ −$3,590 | −$45 |

The two FIFO rows bracket the truth:
- The filled-only count misses 10 sells of pre-May lots.
- The other adds phantom quant-era lots.
- Prices are submission quotes, not fills.

The equity identity is the firmest number: equity fell $3,635, the core
lost $45, nothing else was held, and cash earns about nothing. That leaves
the picks at about −$3.5k.

Against SPY on the same capital and holding periods, the picks trailed by
$1.6k (filled lots, full holding periods) to $3.1k (all rows).

Cross-check from the API's own read models: `/intel/attribution` (30d)
shows −$1,674 (−3.1%) vs SPY −0.8%, with −3.0pp from closed or resized
trades. `/lab/sleeves` puts the core at −$41 in total.

Worst names (all LLM picks): NKE −$513, NFLX −$511, AAPL −$326, GE −$285,
MU −$258, HON −$241, SHW −$240, NVDA −$225, PANW −$188, C −$185,
GOOGL −$180. Best: V +$276, PEP +$201, HD +$172.

**Cash drag vs pick losses.** From 06-02 to 10-16 the book averaged **63.5%
cash** (range 44–87%), hence the beta of 0.09. Because SPY was nearly flat
over this window, cash drag explains little of the *absolute* loss. The
picks lost money outright.

**The LLM has no measured edge.** From `quant.signal_study()` on 44 LLM
buys: 5-day excess vs SPY −0.6% (t −0.96), 20-day +0.65% (t 0.5). Our own
re-cut agrees: +1.0% at 10 days, t≈1.1.

**10-19 → 10-26 (deterministic layer).**
- Picks −$712: GE −$346, NFLX −$248, GOOGL −$177, AMZN −$117.
- Core −$35, in line with SPY.
- Cash fell from 47% to 12%, so the core did fix the cash drag.
- But the dial has been at **+2 (aggressive) since 09-14**: 8% per name,
  4 fresh names/day. Each new pick (KO 10-20, GOOGL 10-21, MSFT + AMZN
  10-22, CAT 10-23) was funded by `core.fund()` selling SPY. The core fell
  from $18.6k to $6.8k and picks reached ~75% of equity by 10-26.
- The quant scorecard is only a recorded prior. The five buys since deploy
  scored composite z −0.80 … +0.92, too few to judge.

**GE and NFLX.** Both were bought 10-15 as explicit "earnings catalyst"
trades, three sessions before their 10-20 prints. That is just outside the
old 2-day blackout. Both were stopped out about 10.8% below peak (−$660
combined). The synthetic stop used 10% rather than the dial's 14% because
of bug 1 below. With 14%, GE would still be held (about +$30 at the 10-26
close) and NFLX would have ended 10¢ above its stop. The trail bug did not
cause these losses; the entry pattern did.

**Concentration this week.** About $19.3k (≈37% of equity) reports this
week:

| Name | Report |
|---|---|
| KO | 10-27 before the open |
| GOOGL, MSFT | 10-28 after the close |
| AMZN | 10-29 after the close |
| CAT | 10-29 before the open |

All were bought 10-20 → 10-23. The new blackout gates new money only; it
does not touch these holdings.

## 2. QA sweep

| Check | Before | After |
|---|---|---|
| `pytest -q` | 437 passed | 454 passed |
| `npm run lint` | clean | clean |
| `tsc --noEmit` | — | clean |
| Playwright `test:e2e` (live stack :3001) | 41/41 passed | 41/41 passed (after the restart) |

## 3. Bugs found and fixed

An independent fresh-context auditor and the data diagnosis found these.
A second fresh-context critic then reviewed the fixes; its findings are
folded in below. Each item has a regression test.

1. **Fresh buys never recorded the dial's trailing stop**
   (`bot/llm/tools.py` place_buy). Severity: cap-violating.
   - Cause: `trail_pct` was written only if a `Position` row already
     existed, and a new name has none until the next 5-minute sync. The
     synthetic stop therefore ran every new buy at the 10% default: 14%
     intended at +2, 7% at −2 (so a *defensive* dial was silently looser).
     All 11 holdings had `trail_pct` NULL on 10-26.
   - Fix: create the row via the existing `_position_row`. The sync no
     longer deletes a row younger than 10 minutes that Alpaca doesn't yet
     report, so a sync whose snapshot predates the fill can't drop it.
   - Tests: `test_fresh_buy_records_the_dials_trail_before_sync`,
     `test_row_place_buy_just_created_survives_a_sync_that_predates_the_fill`.
   - **Not backfilled:** today's 11 rows stay NULL, i.e. 10%. Backfilling
     to 14% would loosen live stops, so that is the user's call (one SQL
     `UPDATE`).
2. **Synthetic stop on extended-hours prints** (`bot/main.py` sync).
   Severity: money-losing (whipsaw exits).
   - Cause: the sync runs 24/7. A thin after-hours print could lift the
     peak, or queue a DAY market sell that filled at the open whether or
     not the price recovered.
   - Fix: peaks update and stops fire only while `market_is_open()`, and
     only from 09:35 ET. The 09:30:00 sync reads marks before the opening
     cross prints. An overnight gap is still sold, by the 09:35 sync rather
     than a queued order at the open. If the clock call fails, the sync
     behaves as before.
   - Test: `test_synthetic_stop_ignores_extended_hours_prints`.
3. **Double sell at 14:15.** Severity: money-losing, low probability.
   - Cause: the 5-minute sync and the midday-cut backstop both fire at
     14:15 and each sells from a snapshot taken at its start. On a whole-
     share position the second sell opens a short.
   - Fix: a shared `_EXIT_LOCK`; whichever runs second sees the first's
     sell as "exit already working". The sync waits at most 120 s for it,
     so a slow cut can't switch the synthetic stops off.
   - Test: `test_cut_backstop_and_sync_hold_the_same_exit_lock`.
4. **`set_trailing_stop` could target the core.** A ≥3% broker stop on a
   whole-share SPY core would sell the benchmark. It now refuses for agent
   sources, like buy and sell already do.
5. **`core.rebalance()` crashed with no core position** when cash was below
   the floor (`AttributeError` on `None.qty`). Now a no-op.
6. **Core buys counted as fresh pick names** in `_buys_today`, which could
   eat a fresh-name slot on a day the core was (re)opened.

Found but **not fixed** (low severity, noted for follow-up):
- The lock does not cover two other paths that could sell beside the
  14:15 cut: the midday routine's last (Ollama) retry, which starts
  ≥ 13:50 and can run past 14:15, and Loop sells in `_agent_tick`.
- A millisecond-wide race: if `place_buy` commits a new row between the
  sync's `SELECT` and its insert, the sync hits a primary-key error and
  that 5-minute cycle is lost. The next cycle runs normally.
- On half-day sessions (next: 2026-11-27) the 13:00 midday routine and the
  14:15 backstop both run after the 13:00 close, so the cut doesn't happen
  that day.
- `proposals._claim` marks an expired proposal and then raises in the same
  transaction, rolling the mark back. The 5-minute expiry job corrects it.
- 332 April trades never left `submitted`; realized-P/L analytics before
  05-08 are approximate.

## 4. Ideas ported, with evidence

### A. Earnings buy blackout: 2 → 7 calendar days (tightened)

7 calendar days covers at least 5 sessions before every report. Event study
on our universe (`price_history` × `earnings_calendar`, 162 reports, entry
k sessions before the reaction day, excess vs SPY, t-stats also clustered
by reaction date):

| Hold | n | mean | median | sd | hit | t | p5 |
|---|---|---|---|---|---|---|---|
| buy −3 → sell at reaction | 162 | +0.20% | +0.10% | 7.4% | 51% | 0.35 | −11.1% |
| buy −3 → sell +5 | 162 | −0.63% | −1.67% | 8.5% | 42% | −0.94 | −12.2% |
| buy −5 → sell at reaction | 162 | +0.35% | −0.29% | 8.5% | 49% | 0.53 | −9.9% |
| buy −5 → sell +5 | 162 | −0.51% | −1.79% | 9.5% | 38% | −0.68 | −10.6% |
| *same-length holds with no report (controls)* | ~4,700–5,100 each | −0.02 … −0.07% | | 4.7–8.1% | | | −5.5 … −9.3% |

Reaction-day abnormal moves: mean |gap| 5.0%; 36% exceed 5%.

What this shows:
- Buying ahead of a print earned nothing measurable, with every |t| < 1.6
  (date-clustered |t| ≤ 1.6).
- It raised volatility 1.4–1.6× when the position exits at the print
  (3-session hold: 7.4% sd against 4.7% with no print), and about 1.2× when
  held 5 sessions past it.
- The p5 tail went from −5.5% to −11%.
- So the trade is risk with no return; blocking it costs no measured
  expectancy.

Controls are drawn only from dates the earnings calendar covers (from
2026-04-28), so no control window hides an unknown report; duplicate
calendar rows are collapsed.

Limit: a 7-day entry blackout does not stop a buy on day −8 that is then
held through the print. Holding through stays the LLM's call (see the
sizing item in §5).

This agrees with Aboody, Lehavy & Trueman (2010) on pre-earnings run-ups
reversing after the report. The broad earnings-announcement premium
(Frazzini–Lamont; Savor–Wilson) is real, but per event it is far smaller
than the earnings-day noise in a 10-name book.

Where it lives:
- `tools.EARNINGS_BLACKOUT_DAYS = 7`, exposed on `/risk/limits`.
- The dashboard's 10 hardcoded "2-day" sites now read
  `useCaps().blackout`.
- The tool description, the Desk prompt and the terminal brief use the
  constant.

### B. Pick budget (new dial-scaled cap)

`picks_max_pct` is 20 / 30 / 40 / 50 / 60% at dial −2 … +2. `place_buy`
refuses when all non-core holdings, plus unfilled buys, plus the order would
exceed it. The rest of the book stays in the SPY core. Sells, the core, the
synthetic stops and the user's own manual ticket and Desk trades
(`manual_trade`) are untouched.

The budget is off when the core is switched off
(`core_sleeve_enabled = 0`), because then the remainder is idle cash, not
the benchmark. The routine prompt, the DIAL panel and the Desk's dial line
all show it, so a refusal is never a surprise.

Evidence:
- The picks carry no measured edge (§1: t 0.5 at 20 days) and lost −$3.5k
  since 06-02 while the core tracked SPY.
- At +2 nothing stopped them displacing the core: the gross cap counts
  picks only and treats the core as cash, so picks could reach 90%.
- With zero edge, every dollar moved from picks to SPY lowers idiosyncratic
  variance at no measured cost. This is the core-satellite construction the
  2026-10-19 design intended.

The values bracket the pre-core era (picks were 13–56% of equity Jun–Oct)
and leave the core at least 28% even at +2. They are a judgment call, not a
fit. The comment in `config.py` names the evidence that should raise them:
`signal_study()["llm_buys"]` 20-day t ≥ 2.

**Effect today:** picks are ~75% of equity at +2 (60% budget), so the
execute routine **cannot open new names** until about 15pp of picks are sold
or stopped out.

### C. IC bench reports its minimum detectable IC (honesty)

`quant.bench` now adds `mde_ic`, the mean IC that would just reach t = 2 on
that sample. On our data it is **0.049–0.083**:

| Factor | IC | MDE |
|---|---|---|
| mom_12_1 | 0.013 | 0.069 |
| strev | −0.006 | 0.049 |
| low_vol | −0.040 | 0.062 |
| composite | −0.022 | 0.048 |

For calibration, qlib's LightGBM on Alpha158 reaches about 0.04–0.045 IC,
and single large-cap factors sit around 0.01–0.03. So **"dead" here means
"unresolved", not "refuted"**. The "never a hard gate until alive" rule
stays, but no realistic factor will clear it on ~2 years of ~90 names.

## 5. Rejected, and why

- **Wider, vol-scaled or no stops.** The bot's own sells looked like
  "selling the low": sold names beat SPY by +2.5% over the next 10 sessions,
  n = 33, unclustered t ≈ 2.2. A universe-wide check of the *same triggers*
  does not confirm it. Over 89 names and 2 years, with first-cross events, a
  20-session cooldown and date-clustered t, a drop of 7% or 10% from the
  20-day or 60-day peak was followed by excess returns of −0.21% … +0.33%
  at 5, 10 and 20 sessions, all |t| < 1. Only 14% drawdowns show a weak
  rebound (t 0.9–2.6 across 6 cuts; not robust to multiple testing).
  Kaminski & Lo predict exactly this neutrality for stops on non-trending
  returns. The own-sell result is treated as noise. The stops stay as risk
  control, with no change.
- **New price factors (qlib Alpha158-style, more academic factors).** With
  an MDE of 0.05–0.08 none can pass the bench, and testing more of them only
  adds multiple-testing false positives. Alpha158 on 90 names × 500 days
  would overfit.
- **Volatility-timing the SPY core (Moreira–Muir).** Fails in real time
  across 103 strategies (Cederburg et al. 2020). A long-only core capped at
  88% can only de-risk, so it would miss rebounds.
- **Sizing positions down before prints.** Variance-only, with no expected
  return change. Partly covered by the dial; left to the user.
- **TradingAgents.** Sharpe 5–8 on 3 tickers × 3 months with no costs,
  which is not evidence. Its reflection loop is roughly our weekly review.
- **FinRL** (deep RL on the Dow 30; needs far more data), **freqtrade
  protections** (engineering defaults with no published evidence; we
  already have the wash window, PAUSE and the dial), **ai-hedge-fund
  personas** (unvalidated).
- **Raising the core target above 88%.** The 90% gross cap binds first.
- **PEAD (`ear_drift`) weight.** The bench says "insufficient" (n=24), and
  Martineau (2022) finds the drift gone outside microcaps since about 2006.
  It stays a recorded prior only.

## 6. Hard invariants: what changed

**Nothing was weakened.**
- *Tightened:* earnings blackout 2 → 7 days.
- *New cap:* pick budget.
- *Restored:* the dial's trailing stop is now actually enforced on new
  names. At +2 that makes new names' synthetic trail **wider** (14%) than
  the 10% they were wrongly getting. That is the user-set dial working as
  documented, not a loosening by this sweep.
- *Exit timing:* the synthetic stop no longer acts outside regular hours.
  An overnight gap is sold at the first in-session sync instead of a queued
  open order; the fill time is effectively the same.

## 7. Deployment and what is still open

- **Deployed:** the stack restarted at 22:47 PT on 10-26 (01:47 ET on
  10-27), well before the 07:00 ET premarket. Leaving it running was not
  safe: routines import `runner`/`prompts` lazily, so the old process would
  have rendered the new `prompts.py` against the old in-memory config at
  07:00 ET and hit `KeyError('picks_max_pct')`, losing premarket and
  execute.
- **Verified after the restart:**
  - `/risk/limits` returns `earnings_blackout_days: 7`.
  - `/bot/appetite` at +2 returns `picks_max_pct: 0.6`.
  - Premarket, execute and midday all render their prompts in a fresh
    process.
  - A live `review_buy` (read-only) is refused for XOM by the 7-day
    blackout, and for WMT by the pick budget ("picks would reach $39,911,
    77% of equity … over the 60% budget").
  - The dashboard shows the "7-day blackout" copy and the DIAL panel's
    "Pick budget 60%" row, with no console errors.
- **Consequence for today's session:** the execute routine cannot open new
  names until about 15pp of picks are sold, stopped out or cut. The
  midday sells, the synthetic stops and the cut backstop are unchanged.
- Suggested for the user, not done here:
  - **Consider the dial at 0.** At +2 the bot takes maximum exposure to a
    signal with no measured edge.
  - Backfill `trail_pct` for the 11 current holdings if you want the dial's
    14%.
  - Redeploy the hosted dashboard (`cd dashboard && vercel deploy --prod`)
    once Tailscale is back.
  - Re-check the pick budget when the LLM-buy event study reaches t ≥ 2 at
    20 days.
- Honest expectation: with the picks at zero measured edge, the best
  achievable is about SPY minus costs, with less tracking error. These
  changes cap the damage the picks can do. They cannot create an edge that
  the data doesn't show.

Sources: Aboody, Lehavy & Trueman 2010 (via CXO Advisory); Frazzini &
Lamont, NBER w13090; Kaminski & Lo, MIT DSpace 1721.1/114876; Lo & Remorov
(stop-losses on stocks); Han, Zhou & Zhu 2016 (momentum stop-loss); Moreira &
Muir 2017; Cederburg et al. 2020 (JFE 138:95); Martineau 2022; Bessembinder
2018; qlib benchmarks (github.com/microsoft/qlib/tree/main/examples/benchmarks);
FINSABER (arXiv 2505.07078); TradingAgents (arXiv 2412.20138).
Analysis scripts used for every number above: `scripts/_sweep_2026_10_26/`.
