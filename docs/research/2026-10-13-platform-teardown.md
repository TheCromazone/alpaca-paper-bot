# Platform teardown: what to steal for the CROMAZ bot + Terminal

Research date: 2026-10-13. Every claim has a date and a link. **UNVERIFIED** marks anything I could not confirm from a primary source.

---

## A. Robinhood agentic features: the exact list

| Feature | What it does | Approval model | UI pattern | Date | Source |
|---|---|---|---|---|---|
| **Agentic Trading (Trading MCP)** | Bring-your-own agent (Claude Code/Desktop, ChatGPT, Codex, Cursor, Grok, any MCP client) over OAuth to `agent.robinhood.com/mcp/trading`. The agent can read all of your accounts but trades only in a **dedicated agentic account** funded separately. Launched in beta with equities only; options and crypto came later. | **Trade approvals are OFF by default for MCP accounts** and ON by default for built-in agents. "Certain trades may still require your approval even when trade approvals are turned off." | A push notification on **every** agent trade, plus a **real-time activity feed and P&L** in the app. All agent orders appear in the account's *Activity* section. You can disconnect the agent with one tap. | 2026-05-27 (crypto added 2026-07-20) | [RH newsroom](https://robinhood.com/newsroom/robinhood-is-now-open-to-agents/), [RH support: Trading with your agent](https://robinhood.com/us/en/support/articles/trading-with-your-agent/), [Genfinity 07-21](https://genfinity.io/2026/07/21/robinhood-agentic-trading-crypto-ai-agents/) |
| **MCP tool surface (~90 tools)** | Account: `get_portfolio`, `get_realized_pnl`, `get_pnl_trade_history`, tax lots. Market: historicals, fundamentals, `get_equity_technical_indicators`, earnings calendar/results/**transcripts**, **SEC filing index/facts**, **`get_politician_trades`**, analyst ratings, news. Trading: **`review_equity_order` ("simulate an equity order and get pre-trade warnings")**, then `place_`/`cancel_`. Approvals: `get_trade_approvals`, `decline_trade_approval`. Scanner: `create_scan`/`run_scan`/`preview_scan`. Alerts: `create_alert`, `get_alert_log` ("alerts that have fired"). Advanced (OCO) orders. Legend: `get_legend_layouts`, `add_legend_indicator`. | Review step is separate from place. | n/a | page current as of 2026-10 | [RH support](https://robinhood.com/us/en/support/articles/trading-with-your-agent/) |
| **"Safety-always" controls** | **Preview Trades**: "agents will preview orders with customers whenever they ask to place a trade". **Fraud review**: support "can review exactly what you asked the agent to do, see what it actually did". Instant disable. | Preview before submit | Shows *intent vs. action* side by side | 2026-05-27 | [RH newsroom](https://robinhood.com/newsroom/robinhood-is-now-open-to-agents/) |
| **Account isolation** | Up to 10 agentic accounts, each funded with its own budget, plus capital allocations, spending caps and alert thresholds. | n/a | One account tab per agent | 2026-07-21 | [Genfinity](https://genfinity.io/2026/07/21/robinhood-agentic-trading-crypto-ai-agents/) (secondary) |
| **Robinhood Agents (built-in)** | In-app chat agent. You name it, open the agentic account, and pick a model (Fortune's demo offered GPT-6 Luna, GPT-6 Sol and Opus 4.8). It researches, builds strategies and trades. Usage is billed by tokens; Luna is free through year-end. It cannot use margin at launch. | **Approval ON by default**, can be toggled at any time. "With approvals on, your agent cannot place an order until you approve it." Approval is forced for crypto in CA/CT. | Chat, then a proposed order you "review and manually place". External MCP agents are monitored "alongside Robinhood Agents in the app". | announced 2026-09-29 | [RH HOOD Summit 2026](https://robinhood.com/newsroom/hood-summit-2026/), [robinhood.com/us/en/agents](https://robinhood.com/us/en/agents/), [Fortune 09-29](https://fortune.com/2026/09/29/robinhood-trading-agents-hood-openai-anthropic/) |
| **Loops** | Turns a strategy into "a standing, ongoing instruction": for example, check the market every morning and trade if conditions are met, or run overnight. Can be paused or turned off, but "positions or orders already placed will not be automatically reversed". | Runs without per-trade approval | Toggle per Loop | **"Coming soon", no date** | [RH HOOD Summit 2026](https://robinhood.com/newsroom/hood-summit-2026/) |
| **Agent Apps** | Paid third-party data plugged into the agent, 11 providers at $5–30/mo, e.g. Unusual Whales $30, Nasdaq Investor Intelligence $10, **Quiver Government Tracking (congress trades) $10**, SpotGamma $10, Narravance social-chatter detector $8. Fiscal.ai is coming. | n/a | In-app store | 2026-09-29 | [RH HOOD Summit 2026](https://robinhood.com/newsroom/hood-summit-2026/) |
| **Agents inside Legend** | Run third-party agents natively in Legend through the Trading MCP. | n/a | Desktop widget | 2026-09-29 | [RH HOOD Summit 2026](https://robinhood.com/newsroom/hood-summit-2026/) |
| **Cortex v1: Stock Digests + Trade Builder** | Digests answer "why is this stock moving" on the stock page. Trade Builder turns a view into an options trade. "Cortex is not placing trades for you." | n/a | Summary card on the detail page | 2025-03-27 | [RH newsroom](https://robinhood.com/newsroom/introducing-strategies-banking-and-cortex) |
| **Cortex next-gen + Portfolio Digests** | Portfolio Digests show the **top return driver, top mover, upcoming earnings/splits for your holdings, and a comparison with the S&P 500**, refreshed several times a day "or whenever news breaks". Cortex also takes plain-English buy/sell instructions. Rollout to Gold started Q1 2026; Digests have been used by about 1M customers. | Customer stays in control | Home-screen digest | 2025-12-16; Q1-26 | [RH Presents YES/NO](https://robinhood.com/newsroom/robinhood-presents-yes-no-event/), [Q1-26 results](https://investors.robinhood.com/news-releases/news-release-details/robinhood-reports-first-quarter-2026-results) |
| **Cortex custom indicators and scans** | "Tell Cortex what you want to see on your chart", with no coding. The scanner widget "monitor[s] the market for matches" and lets you go "from scan to execution in seconds". | n/a | Legend widget | announced 2025-09-10 for "early next year" | [HOOD Summit 2025](https://robinhood.com/newsroom/hood-summit-2025-news/) |
| **Robinhood Strategies** | Managed portfolios at 0.25% a year, capped at $250 for Gold members. | Managed | n/a | 2025-03-27 | [RH newsroom](https://robinhood.com/newsroom/introducing-strategies-banking-and-cortex) |
| **Legend desktop** | Over 90 indicators, futures (40+ CME products), ladder widget, options simulated returns, **draw syncing across charts of the same symbol**, widget linking, saved layouts, tick/range/custom intervals. **Auras**: the background tint follows the *trading session* (pre-market 7–9:30, market, extended, overnight, closed), *portfolio up/down since the prior close*, or *BTC*; a *Focus* aura dims the background and raises nav contrast. "Helios" engine work for faster charts. | n/a | Widget grid | 2025-09-10; 2026-09-29 | [Widgets](https://robinhood.com/us/en/support/articles/widgets-in-robinhood-legend/), [Auras](https://robinhood.com/us/en/support/articles/auras-on-legend/), [HOOD 2025](https://robinhood.com/newsroom/hood-summit-2025-news/) |
| **Visual and motion language** | The Product Creative team ships motion as **Lottie**. Animated loaders "significantly lo[wered]" perceived wait, and motion is meant to create "screenshotable moments". Mobile themes include **"market hours"** and an accessible red-green palette. Robinhood **removed trade confetti on 2021-03-31** after Massachusetts regulators cited it as gamification. | n/a | n/a | various | [LottieFiles case study](https://lottiefiles.com/case-studies/robinhood), [RH accessibility](https://robinhood.com/us/en/support/articles/accessibility-options/), [CNBC 2021-03-31](https://www.cnbc.com/2021/03/31/robinhood-gets-rid-of-confetti-feature-amid-scrutiny-over-gamification.html) |

**Robinhood claims I could not verify:**
- Cortex custom indicators: still listed as "coming later this year" on 2026-09-29, so the early-2026 target slipped. The *scanner* exists in some form, because the MCP exposes `create_scan`/`run_scan`. In-app availability is unconfirmed.
- Robinhood Agents rollout breadth is disputed. Fortune says all of Robinhood's ~29M customers get access "starting this week"; other outlets say a randomized rollout over weeks. Status on 2026-10-13 is unconfirmed.
- Agent Apps pricing conflicts. The newsroom lists paid apps with a one-month trial; Fortune says "free access" to providers.
- "Beta by email invite" (May) comes only from third-party reviews.
- No official Robinhood source documents number-ticker or chart-scrub haptics.
- The "3D glass flowing ring charts" claim (Design Compass) could not be fetched.

---

## B. Other platforms: only the features that matter for a single-user LLM paper bot

### Bloomberg Terminal
- **ASKB** (beta from 2026-02-24). A conversational interface backed by "a coordinated network of AI agents operating in parallel" over news, filings, research and data. Answers carry **transparent source attribution**, and it **emits BQL** for any data analysis. **ASKB Workflows** save multi-step tasks (earnings prep, post-event analysis) as reusable templates that you can "rerun across securities or time periods". [TheTrade](https://www.thetradenews.com/bloomberg-embeds-agentic-ai-into-the-terminal/)
- **ASKB roadmap** (2026-04-16): ASKB plus **PORT** to "analyze positions and active bets, explain drivers of historical performance". Recurring tasks such as **Customised Morning Briefs can be scheduled by time *or* by market trigger**. [Bloomberg PR](https://www.bloomberg.com/professional/insights/press-announcement/bloomberg-unveils-askb-roadmap-for-clients-to-augment-their-investment-process-with-agentic-ai/), [A-Team](https://a-teaminsight.com/blog/inside-bloombergs-askb-roadmap-the-data-moat-behind-the-ai/). **UNVERIFIED:** general availability, and the ~$30k/yr price.
- **AI document tools**: Earnings Call Summaries link each bullet to the transcript section. **Document Insights** (2025-04) lets you ask questions of a filing. **Document Search & Analysis** synthesizes across multiple documents and lets you "cross-examine … via tables" (demoed 2025-11). [IT Brew](https://www.itbrew.com/stories/2025/11/19/bloomberg-new-ai-tool-for-terminal). **UNVERIFIED:** that DS&A shipped.
- **News sentiment (BSV/TREN)**: each story gets a polarity (−1/0/+1) **plus a 0–100 confidence**. Company scores are a confidence-weighted average, published intraday and as a daily score at about 09:05 from the prior 24h. [Bloomberg blog](https://www.bloomberg.com/professional/blog/can-get-edge-trading-news-sentiment-data), [Atlanta Fed deck 2018](https://www.atlantafed.org:443/-/media/documents/news/conferences/2018/0506-financial-markets-conference/presentations/mann.pdf)
- **PORT**: ex-ante tracking error, historical and Monte Carlo VaR, **historical stress scenarios** (Lehman 2008) and custom scenarios, **Brinson and factor attribution** that drills down from sector to holding. [Bloomberg PORT](https://professional.bloomberg.com/products/bloomberg-terminal/portfolio-analytics)
- **EVTS**: an events calendar for a portfolio or watchlist, with live transcripts and an Outlook sync. [Bloomberg earnings-season page](https://professional.bloomberg.com/explore/earnings-season-with-the-bloomberg-terminal/)
- **Function set** ([UDel list](https://lerner.udel.edu/seeing-opportunity/bloomberg-functions-list), [CFI](https://corporatefinanceinstitute.com/resources/equities/bloomberg-functions-shortcuts-list/)):

  | Function | What it is |
  |---|---|
  | **BLP Launchpad** | Custom screen built around a stock monitor |
  | **ALRT** | Price alerts |
  | **EQS** | Screener |
  | **MOST** | Most-active stocks |
  | **WEI** | World equity indices |
  | **IMAP** | Global equity performance map |
  | **RV** | Relative valuation against peers |
  | **BI** | Bloomberg Intelligence research |
  | **MRR** | Member-ranked returns |
  | **ANR** | Analyst recommendations |
  | **ERN/EE** | Earnings summary / earnings estimates |
  | **CACS** | Corporate actions |
  | **NSE** | Custom news search |
- **Design principle**: "We're hiding complexity". Even moving a button is disruptive for power users. [Tech at Bloomberg, 2022-12](https://www.bloomberg.com/company/stories/how-bloomberg-terminal-ux-designers-conceal-complexity)

### thinkorswim (Schwab)
- **Analyze tab**: simulated trades, **Risk Profile** (blue line = value at expiry, purple = today's value; price slices default to ±10%), Probability Analysis, Earnings, **thinkBack**. [toslc Analyze](https://toslc.thinkorswim.com/center/howToTos/thinkManual/Analyze)
- **thinkOnDemand**: replay a past session tick by tick with simulated trades, separate from **paperMoney** (live data, fake money). The lookback window is inconsistent across sources ("several months" vs back to 2009). [Schwab](https://www.schwab.com/learn/story/ways-to-get-started-with-thinkorswim)
- **Stock Hacker**: scan over a watchlist, GICS group or "intersect with" another list, with any/all/none filter groups. **Sizzle Index** = today's option volume ÷ 5-day average, and **can be saved as an alert**. [Sizzle](https://toslc.thinkorswim.com/center/howToTos/thinkManual/Scan/Stock-Hacker/Sizzle-Index)
- **MarketWatch**: Alerts (rules on price or a condition), **Visualize heat map where saturation encodes magnitude**, and a **Calendar** of earnings, conference calls, economic releases, dividends and splits per watchlist. [MarketWatch](https://toslc.thinkorswim.com/center/howToTos/thinkManual/MarketWatch), [Visualize](https://toslc.thinkorswim.com/center/howToTos/thinkManual/MarketWatch/Visualize)
- **Active Trader ladder**: per-price volume, working orders at each level, zoomable increments. [AT Ladder](https://toslc.thinkorswim.com/center/howToTos/thinkManual/Trade/Active-Trader/AT-Ladder)
- **Sounds**: opening and closing bell sounds that can be replaced with custom ones. [toslc Setup](https://toslc.thinkorswim.com/center/howToTos/thinkManual/Getting-Started/thinkorswim-Setup)
- **No AI assistant in thinkorswim.** Schwab's "Charley" assistant (rolling out from 2026-10) covers Schwab.com and Mobile only. [Schwab PR](https://pressroom.aboutschwab.com/press-releases/press-release/2026/Meet-Charley-Schwabs-New-AI-Powered-Assistant-Designed-to-Help-Clients-Get-Answers-and-Take-Action/default.aspx)

### Others
- **IBKR** (2026-06-01): a Claude connector generates trade *instructions*. These land in **a dedicated "AI Instructions" tab on the Orders page, where the client approves submission**. At launch it covered equities and ETFs with market and limit orders. Example prompt: "Tech is 18%; what would it take to get to 10%?" The AI Hub also has **AI Screeners** that "blend multiple factors into a ranked best-match score", **AI News Summaries** filtered to your holdings that flag important articles automatically (available in TWS), IBot, and Ask IBKR. [IBKR PR](https://www.interactivebrokers.com/en/general/about/mediaRelations/6-1-26.php), [AI Hub](https://www.interactivebrokers.com/en/trading/ai-hub.php). **UNVERIFIED:** "Mosaic AI summaries" as a product name.
- **Public.com** (Agents from 2026-03-31; Kalshi event agents from 2026-09-24):
  - The AI "evaluates your instructions and asks what's missing — like account, size, or timing" before it proposes a workflow.
  - **Every Agent requires explicit sign-off.** The agent then "executes your workflow exactly as defined"; Fortune describes this as turning the request into **fixed rules**.
  - The **activity feed logs every action, "with added context when a condition was checked and didn't meet your criteria"**, and each agent keeps its own trade ledger.
  - **Generated Assets**: a prompt becomes an index, which you can backtest against the S&P before investing.
  - [public.com/ai-agents](https://public.com/ai-agents), [Fortune](https://fortune.com/2026/09/24/public-ai-trading-agents-prediction-markets-kalshi-tie-up/)
  - **UNVERIFIED:** a current "Alpha" product. No 2026 source mentions it.
- **TrendSpider Sidekick** (Sept-2026 changelog):
  - **Agentic strategy builder**: generates ideas, backtests them in parallel, works on entries until there is "real signal", then tunes exits and ranks the results.
  - **Interactive strategy tiles in chat**: a mini equity curve plus win %, max drawdown and expectancy, with one-click open/test/bot.
  - **Live progress in chat**: fetched-data labels persist and a progress bar shows while scanning.
  - **Backtests "What if I bought MSFT any time a Republican buys."**
  - Guardrail: Sidekick "cannot create a bot that places trades"; you must attach a webhook manually.
  - [TrendSpider changelog](https://trendspider.com/blog/september-2026-changelog/)
- **TradingView**:
  - **AI Chart Copilot**: public beta 2026-04-02, native in Supercharts by September. It can "set alerts at every level it just identified … in one go" and list, pause, restart or delete alerts through conversation. [TV blog](https://www.tradingview.com/blog/en/tradingview-ai-chart-copilot-beta-57730/)
  - **MCP server**: public beta 2026-09-16, OAuth 2.1, covers watchlists and alerts. [TV news](https://www.tradingview.com/news/cryptobriefing:c81f3a880094b:0-tradingview-enables-ai-agent-connectivity-via-mcp-server-in-public-beta/)
- **Composer**: describe goals and risk concerns, and AI builds a "symphony" showing cumulative return, Sharpe and the benchmark *before* it runs. Also a **Historical Allocation Graph** of holdings over time, and fees and slippage modeled. [composer.trade](https://www.composer.trade/)
- **Webull Vega** (2026-08-20 post):
  - **Portfolio Review** "evaluates your portfolio against your own stated behavior and goals, flagging misalignment".
  - Voice orders with "live interpreted details shown before you confirm".
  - Unusual-options flags.
  - [Webull blog](https://www.webull.com/blog/251-Inside-Webull-s-AI-Toolkit-Every-AI-Feature-You-Can-Actually-Use-Right-Now)
- **eToro** (2026-07-07): Tori is a *proactive* agent that "doesn't wait to be asked". Its insights also reach WhatsApp and Apple Watch, and **each AI agent trades inside its own sub-account**. [GlobeNewswire](https://www.globenewswire.com/news-release/2026/07/07/3323457/0/en/etoro-launches-new-app-ai-first-smart-and-social.html)
- **Perplexity Finance**: an Earnings Hub that summarizes calls live; ownership tabs for Holders, Insiders and **Politicians**; and **Tasks**, which run a recurring research query on a schedule. [Substack guide](https://sidsaladi.substack.com/p/perplexity-finance-101-2026-the-complete) (secondary)
- **Fiscal.ai** (formerly FinChat, renamed 2025-06): Copilot answers cite transcripts, filings and press releases, and it has an MCP server. [WallStreetZen](https://www.wallstreetzen.com/blog/finchat-io-fiscal-ai-review/) (secondary)
- **Koyfin**: custom dashboards, reusable "Custom Views" column sets, and alerts on price, technicals or valuation **with notes for next steps**, plus a full-text transcript keyword search. [koyfin.com/features](https://www.koyfin.com/features/). AI features are thinly sourced.

---

## C. Steal list (ranked)

Ranked for fit with what already exists: 5 routines, the confirm-gated Desk, caps in `tools.py`, the panels, and free data. The dashboard already has tick-flash keyframes, a Heatmap, MarketMonitor, ThesisBoard, PoliticianBoard and EarningsPanel. It has **no alerts system** and **no number-roll library**.

1. **[BOTH] Proposal queue with a per-routine approval mode. Effort M.** `execute`/`midday` write *proposed* orders into a `proposals` table, and the auto/queue mode is stored per routine. The dashboard gets an "AI INSTRUCTIONS" panel (IBKR) where each proposal can be approved or declined. Mirror Robinhood's defaults: built-in = approvals ON, external = OFF. *Why:* this is the defining pattern of every 2026 agentic broker.
2. **[BOT] `review_buy` / `review_sell` tools. Effort S.** A dry simulation that runs `assess_llm_buy` and the caps and returns warnings without submitting (Robinhood `review_equity_order`). The model must review before it places. *Why:* fewer rejected tool calls, and the warnings feed straight into the Desk card.
3. **[BOTH] One-tap kill switch (PAUSE). Effort S.** A `bot_settings.paused` flag checked by every order handler and by `sync_account`, toggled from the top bar or `/bot/pause` (Robinhood "disconnect at any time"). *Why:* essential once Loops exist.
4. **[BOTH] Unified agent activity feed with "checked, not met" entries. Effort S–M.** Merge `llm_runs.tool_trace`, `job_runs` and trades into one feed. Log non-actions, for example "MSFT −6.2% < 7% cut, no sell" (Public). Show an **asked-vs-did** view (Robinhood fraud review) and a toast on every fill. *Why:* trust comes from visible reasoning, including the reasons it did nothing.
5. **[BOT] Loops: standing conditional rules. Effort M–L.** The Desk compiles natural language into a *fixed* JSON rule (asking first for size, timing and account, as Public does). The user signs off on a confirm card. The rule is evaluated in the 5-minute `sync_account` job, and actions go through the same `tools.py` handlers. *Why:* this is Robinhood's next product, and the scheduler is already in place.
6. **[BOTH] Alerts engine (ALRT, TOS study alerts, TV Copilot). Effort M.** An `alerts` table covering price, % move, indicator, news-sentiment shock and politician filing, plus an `alert_log`. Desk tools `create_alert`, `list_alerts`, `pause_alert`, plus bulk "alert at every level you found". *Why:* currently missing, and cheap given the existing 5-minute loop.
7. **[BOTH] Portfolio Digest panel (Cortex). Effort S.** The `close` routine emits the top return driver, top mover, held names with upcoming earnings, and the gap vs SPY, as structured JSON rendered by the Brief panel. *Why:* all the data already exists.
8. **[BOTH] Saved workflows and trigger-scheduled briefs (ASKB Workflows). Effort M.** Store a premarket "brief template" and let the Desk "rerun the earnings-prep workflow on NVDA". Add *market-trigger* runs, for example VIX up 15% intraday fires an ad-hoc risk brief. *Why:* turns the fixed cron into event-driven research.
9. **[BOTH] Attribution, PORT-lite. Effort M.** Brinson allocation vs selection against SPY sector ETFs (already in `MONITOR_EXTRA`), plus **per-routine and per-signal attribution**: P/L from politician-sourced buys vs news-sourced buys. *Why:* this is what the weekly review needs to propose real `strategy.md` edits.
10. **[BOTH] Routine replay, thinkBack for LLM runs. Effort M.** Scrub any past `LLMRun`: tool calls in order, with the `price_history` state on that date and the outcome N days later. *Why:* post-mortems become visual, and `_postmortem.py` already exists.
11. **[BOT] Shadow backtests for weekly-review proposals (Composer, TrendSpider). Effort L.** Run each proposed rule change, or "buy when Pelosi buys", over `price_history` and `signals`. Return a tile with an equity curve, win %, max drawdown and expectancy. *Why:* it turns the "user applies manually" step into an evidence-backed decision.
12. **[UI] Interactive tiles in Desk chat (TrendSpider). Effort S.** Strategy, proposal and position tiles with a sparkline and one-click actions (open security page, create alert, queue order). *Why:* the Desk already streams `chart` events.
13. **[BOT] Natural-language screener (Cortex scans, IBKR AI Screener, EQS). Effort M.** The Desk compiles a prompt into filters over the universe (`price_history`, `company_profiles`, signals, earnings) and returns a **ranked best-match score**. *Why:* premarket idea generation.
14. **[BOT] Strategy-drift audit (Webull Portfolio Review). Effort S.** Nightly check of the book against `strategy.md`: stale theses, holding-period overruns, sector creep, cash below target. Flag as alert chips. *Why:* enforces the prompt-only rules that `tools.py` cannot.
15. **[UI] Session aura (Legend Auras). Effort S.** The background tint follows the NY session (pre-market, regular, after-hours, overnight, closed), with an optional P/L aura and a Focus mode. *Why:* ambient state at almost zero cost.
16. **[UI] EVTS-style events timeline. Effort S–M.** One lane each for held-name earnings, FOMC/CPI (FRED release dates), the bot's routine schedule (`bot/schedule.py`) and PTR filings. *Why:* the TOS Calendar and EVTS merged into one.
17. **[BOTH] Sentiment v2 (BSV/TREN). Effort S–M.** Add a confidence per story, a confidence-weighted company score, an intraday trend sparkline, and an "opened at 09:05" daily score that feeds `premarket`. *Why:* the existing VADER feed gains rigor.
18. **[BOTH] Agent tool parity with the Robinhood MCP. Effort S per tool.** Add `get_realized_pnl(window)`, `get_pnl_trade_history`, SEC XBRL company facts (free `data.sec.gov/api/xbrl/companyfacts`), earnings history, and analyst ratings (yfinance). *Why:* Robinhood's agents get these tools, so the Desk should too.
19. **[UI] What-if card on proposals (TOS Risk Profile). Effort M.** For a proposed buy, show P/L at the stop, at the cut and at +10/20%, the resulting cash %, the sector weight, and the guard line. *Why:* makes approval an informed decision rather than a reflex.
20. **[BOTH] Virtual sleeves, i.e. agent sub-accounts (Robinhood up to 10 agentic accounts, eToro sub-accounts). Effort L.** Tag every trade with a sleeve (LLM, quant tick, Desk-manual) with separate budgets and equity curves inside the one paper account. *Why:* clean A/B between strategies.
21. **[BOT] Optional: expose the bot as an MCP server. Effort M.** Read tools plus confirm-gated writes, so Claude or Codex desktop can drive it, as Robinhood, TradingView, IBKR, Public and Fiscal.ai all now offer.

---

## D. Motion and visual language: 15 implementable techniques

1. **Rolling-digit odometer for equity and P&L.** `@number-flow/react` uses `Intl.NumberFormat`, a `NumberFlowGroup` keeps a price and its delta in sync, and it respects reduced motion. Robinhood's "flipping number" price is noted in [UX Bootcamp's critique](https://bootcamp.uxdesign.cc/ux-tricks-from-robinhood-app-c485d6fba7a8). [NumberFlow npm](https://npmjs.com/package/@number-flow/react)
2. **Tick flash with a two-phase timing.** About 500ms flash, then about 1s fade (AG Grid exposes `cellFlashDuration` and `cellFadeDuration` separately). Tune the existing `flash-up`/`flash-down` keyframes to match. [AG Grid](https://www.ag-grid.com/react-grid/flashing-cells/)
3. **Session aura.** A full-canvas radial tint by trading session. [Legend Auras](https://robinhood.com/us/en/support/articles/auras-on-legend/), plus the Robinhood mobile "market hours" theme.
4. **P/L aura.** A 4–6% opacity green or red glow at the canvas edge, driven by the day's change (Legend "portfolio performance" aura).
5. **Focus mode.** Dim the chrome and raise content contrast while the Desk is streaming or a confirm card is open (Legend "Focus" aura; Linear's 2026 refresh dimmed sidebars, [changelog](https://linear.app/changelog/2026-03-12-ui-refresh)).
6. **Scrub crosshair with a baseline.** Long-press or hover scrubs with a detail readout against the prior-close baseline. [Robinhood Spark](https://p.codekk.com/detail/Android/robinhood/spark), [RH advanced charts](https://robinhood.com/us/en/support/articles/using-advanced-charts)
7. **Direction-gradient area fill.** Two gradients, one for an upswing and one for a downturn, used "as the principal signal for change" (Robinhood 24h-market case study, cited by search; the page now returns 404, so **UNVERIFIED**).
8. **Chart draw-on.** A `stroke-dashoffset` path reveal on first paint and on a symbol switch. This is a generic technique with no platform attribution; reuse the existing `desk-draw` keyframe.
9. **Agent live-progress labels that persist.** Show which data was fetched and a progress bar while scanning, and leave the labels in the transcript afterwards. [TrendSpider Sept-2026](https://trendspider.com/blog/september-2026-changelog/). Pair with Robinhood's per-trade push notifications and real-time activity feed.
10. **Heat map where saturation equals magnitude.** Hue gives direction and saturation gives size. [TOS Visualize](https://toslc.thinkorswim.com/center/howToTos/thinkManual/MarketWatch/Visualize)
11. **Linked-panel pulse.** When the focused symbol changes, linked panels pulse once, and drawings sync across charts of the same symbol. [Legend widgets](https://robinhood.com/us/en/support/articles/widgets-in-robinhood-legend/)
12. **Lottie or vector loaders for long waits** such as a routine running or the Ollama cold load, which cut perceived wait at Robinhood. [LottieFiles](https://lottiefiles.com/case-studies/robinhood). **Do not celebrate trades**: Robinhood dropped confetti after the regulator complaint ([CNBC 2021](https://www.cnbc.com/2021/03/31/robinhood-gets-rid-of-confetti-feature-amid-scrutiny-over-gamification.html)). Celebrate system milestones instead, such as a routine finishing.
13. **WebGL noise gradient backdrop.** A Stripe-style MiniGL: noise in the fragment shader with colors read from CSS variables, plus a `static` flag. Use amber at very low contrast, pause it when `document.hidden`, and freeze it under reduced motion. [Codrops](https://tympanus.net/codrops/2022/09/26/how-to-recreate-stripes-lava-lamp-gradient-with-three-js)
14. **Opt-in sound cues.** A 09:30 and 16:00 bell plus distinct tones for a fill, a stop and a finished routine. TOS ships replaceable opening and closing bell sounds and up to nine custom alert sounds. [toslc Setup](https://toslc.thinkorswim.com/center/howToTos/thinkManual/Getting-Started/thinkorswim-Setup), [Simpler Trading](https://www.simplertrading.com/?p=801)
15. **Stability as a motion rule.** Animate values, never layout. Bloomberg: "We're hiding complexity", and moving a button disrupts expert users. [Tech at Bloomberg](https://www.bloomberg.com/company/stories/how-bloomberg-terminal-ux-designers-conceal-complexity)

---

## E. Sources

**Robinhood**
- https://robinhood.com/newsroom/robinhood-is-now-open-to-agents/ (2026-05-27)
- https://robinhood.com/us/en/support/articles/trading-with-your-agent/
- https://robinhood.com/us/en/agents/
- https://robinhood.com/newsroom/hood-summit-2026/ (2026-09-29)
- https://fortune.com/2026/09/29/robinhood-trading-agents-hood-openai-anthropic/
- https://techcrunch.com/2026/05/27/robinhood-now-lets-your-ai-agents-trade-stocks/
- https://www.cnbc.com/2026/07/02/robinhood-ceo-ai-agents.html
- https://genfinity.io/2026/07/21/robinhood-agentic-trading-crypto-ai-agents/
- https://sentisense.ai/blog/robinhood-agents-explained/
- https://robinhood.com/newsroom/introducing-strategies-banking-and-cortex (2025-03-27)
- https://robinhood.com/newsroom/hood-summit-2025-news/ (2025-09-10)
- https://robinhood.com/newsroom/robinhood-presents-yes-no-event/ (2025-12-16)
- https://investors.robinhood.com/news-releases/news-release-details/robinhood-reports-first-quarter-2026-results
- https://robinhood.com/us/en/support/articles/widgets-in-robinhood-legend/
- https://robinhood.com/us/en/support/articles/auras-on-legend/
- https://robinhood.com/us/en/support/articles/accessibility-options/
- https://lottiefiles.com/case-studies/robinhood
- https://www.cnbc.com/2021/03/31/robinhood-gets-rid-of-confetti-feature-amid-scrutiny-over-gamification.html

**Bloomberg**
- https://www.thetradenews.com/bloomberg-embeds-agentic-ai-into-the-terminal/
- https://www.bloomberg.com/professional/insights/press-announcement/bloomberg-unveils-askb-roadmap-for-clients-to-augment-their-investment-process-with-agentic-ai/
- https://a-teaminsight.com/blog/inside-bloombergs-askb-roadmap-the-data-moat-behind-the-ai/
- https://www.itbrew.com/stories/2025/11/19/bloomberg-new-ai-tool-for-terminal
- https://www.bloomberg.com/professional/blog/can-get-edge-trading-news-sentiment-data
- https://professional.bloomberg.com/products/bloomberg-terminal/portfolio-analytics
- https://professional.bloomberg.com/explore/earnings-season-with-the-bloomberg-terminal/
- https://lerner.udel.edu/seeing-opportunity/bloomberg-functions-list
- https://corporatefinanceinstitute.com/resources/equities/bloomberg-functions-shortcuts-list/
- https://www.bloomberg.com/company/stories/how-bloomberg-terminal-ux-designers-conceal-complexity

**thinkorswim / Schwab**
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/Analyze
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/MarketWatch
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/MarketWatch/Visualize
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/Trade/Active-Trader/AT-Ladder
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/Scan/Stock-Hacker/Sizzle-Index
- https://www.schwab.com/learn/story/ways-to-get-started-with-thinkorswim
- https://pressroom.aboutschwab.com/press-releases/press-release/2026/Meet-Charley-Schwabs-New-AI-Powered-Assistant-Designed-to-Help-Clients-Get-Answers-and-Take-Action/default.aspx

**Other platforms**
- https://www.interactivebrokers.com/en/general/about/mediaRelations/6-1-26.php
- https://www.interactivebrokers.com/en/trading/ai-hub.php
- https://public.com/ai-agents
- https://fortune.com/2026/09/24/public-ai-trading-agents-prediction-markets-kalshi-tie-up/
- https://trendspider.com/blog/september-2026-changelog/
- https://www.tradingview.com/blog/en/tradingview-ai-chart-copilot-beta-57730/
- https://www.tradingview.com/news/cryptobriefing:c81f3a880094b:0-tradingview-enables-ai-agent-connectivity-via-mcp-server-in-public-beta/
- https://www.composer.trade/
- https://www.webull.com/blog/251-Inside-Webull-s-AI-Toolkit-Every-AI-Feature-You-Can-Actually-Use-Right-Now
- https://www.globenewswire.com/news-release/2026/07/07/3323457/0/en/etoro-launches-new-app-ai-first-smart-and-social.html
- https://sidsaladi.substack.com/p/perplexity-finance-101-2026-the-complete
- https://www.wallstreetzen.com/blog/finchat-io-fiscal-ai-review/
- https://www.koyfin.com/features/

**Motion and visual**
- https://npmjs.com/package/@number-flow/react
- https://www.ag-grid.com/react-grid/flashing-cells/
- https://p.codekk.com/detail/Android/robinhood/spark
- https://robinhood.com/us/en/support/articles/using-advanced-charts
- https://linear.app/changelog/2026-03-12-ui-refresh
- https://tympanus.net/codrops/2022/09/26/how-to-recreate-stripes-lava-lamp-gradient-with-three-js
- https://toslc.thinkorswim.com/center/howToTos/thinkManual/Getting-Started/thinkorswim-Setup
- https://www.simplertrading.com/?p=801
- https://bootcamp.uxdesign.cc/ux-tricks-from-robinhood-app-c485d6fba7a8
