# CROMAZ Terminal — design contract

The dashboard is a **trading terminal**, benchmarked against the Bloomberg
Terminal (Launchpad, GP, PORT, WEI, TOP, ASKB) — and it has to *look better*
than Bloomberg while staying at least as information-dense.

What Bloomberg gets right, and we keep: pure black canvas, amber as the
system color, white data, green/red only for direction, everything is a
panel with a function code, numbers are tabular and right-aligned, tiny
sparklines and range bars everywhere, keyboard-first command line, zero
decoration that doesn't carry data.

Where we beat it: real typographic hierarchy (one condensed sans + one
mono, deliberate sizes), consistent 1px hairline grid, calm color (status
colors are the only saturated pixels), crisp SVG micro-charts, hover
cross-hairs and legends, an intelligence layer (the brief, risk guards,
the bot's reasoning) that Bloomberg makes you dig for.

## Tokens (app/globals.css `:root`)

| token | value | use |
|---|---|---|
| `--bg` | `#000` | canvas |
| `--bg-1` | `#07090c` | panel body |
| `--bg-2` | `#0c1015` | panel header, table header, row hover |
| `--bg-3` | `#131a22` | inputs, selected row, chips |
| `--line` | `#1a212b` | hairlines, panel borders |
| `--line-2` | `#28323f` | stronger dividers, focus-less input border |
| `--ink` | `#e8edf2` | primary data |
| `--ink-2` | `#a7b1bd` | secondary text |
| `--ink-3` | `#6c7785` | labels, axis text |
| `--ink-4` | `#444e5a` | disabled, grid |
| `--amber` | `#ffa21f` | function codes, focus, active tab, the command line |
| `--amber-2` | `#ffc56b` | amber hover / highlight text |
| `--up` | `#20d47b` | positive change |
| `--down` | `#ff4f4f` | negative change |
| `--warn` | `#ffd23f` | warnings (near a stop, blackout) |
| `--alert` | `#c77dff` | states that need action: BREACHED, STALE, DISABLED, MANUAL SELL — never a direction |
| `--blue` | `#3b8cff` | links, selection, the "you own this" outline |
| `--cyan` | `#56d4ff` | the bot / AI layer |

Rules: `--up`/`--down` mean direction ONLY (price/P&L/sign of a change) — status
and alerts use `--alert` (action needed) or `--warn` (watch); never use `--up`/`--down` decoratively; amber is for *system*
affordances (codes, focus, active), not data. Backgrounds stay neutral —
no gradients except the heatmap scale, chart area fills (≤ 18% alpha) and
the cinematic layer's sanctioned ones (see Motion): the ambient backdrop
(≤ 4% visible contrast, behind panels), the session aura (≤ 6% alpha, top
of canvas), the P&L edge aura (≤ 6% alpha, bottom edge) and the ≤ 2%
scanline texture on the chrome bars.

More rules (from the gauntlet's critics):
* Watch states are `.pill.warn` chips, action states `.pill.alert` — never bare
  amber-ish text, which reads as chrome.
* Levels whose sign isn't good/bad (yields, spreads, VIX) show change in
  neutral ink with ▲/▼; only prices, P&L and FX/commodities use up/down.
* Freshness dots are neutral (a pulse means live); never green.
* Stale data (older than one trading day) renders dimmed, with its age
  said once per panel — never per tile, never "computed 0s ago".
* Panel titles never repeat the function code (`RISK Guards`, not
  `RISK Risk guards`).
* Numbers on one screen must reconcile (e.g. 2s10s = 10Y − 2Y as shown).
* One guard calculation (`_guard` in api/terminal.py) feeds PORT, RISK,
  BRIEF and DES: the binding guard is the higher of the trailing stop and
  the −7% cut; "$ below guard" = (guard − last) × qty. Who will act on a
  breach comes from `_stop_protection`: a broker stop, the 5-min synthetic
  stop (scheduler alive, not DRY_RUN — independent of the LLM routines), the
  midday routine (the cut only), or nobody → MANUAL SELL. Alert counts are
  the brief's `counts`, verbatim, everywhere.

## Type

* `--font-sans`: **IBM Plex Sans Condensed** (400/500/600/700) — labels, UI, prose.
* `--font-mono`: **IBM Plex Mono** (400/500/600) — every number, ticker, code, time.
* Base 12px. Panel header 10.5px/600 uppercase, letter-spacing .08em.
  Table body 11.5px mono. KPI value 18–22px mono 500. Hero number (equity) 26px.
* All numbers `font-variant-numeric: tabular-nums`, right-aligned in tables.
* Negative numbers use U+2212 minus (`−`), positives an explicit `+` for changes.

## Primitives (components/term/)

* `Panel` — `code` (amber mono, e.g. `GP`), `title`, optional `sub`, `actions`
  (right side), `live` (freshness dot + age). 1px `--line` border, header 26px
  on `--bg-2`, body `--bg-1`. `flush` prop removes body padding for tables.
* `Seg` — segmented range/option buttons (`1D 1W 1M 3M YTD 1Y MAX`); active =
  amber fill, black text.
* `Spark` — SVG sparkline, colored by first→last direction, optional area fill.
* `RangeBar` — 52-week low→high track with a tick at the current price.
* `Chg` / `Num` — formatted change / number with sign + color.
* `Flash` — two-phase tick flash on change (`glow` for heroes); `RollingNumber`
  — odometer digits for heroes (`value` + `format`); see Motion.
* `heat(pct)` — diverging color for heatmaps.

## Shell

`TopBar` (logo, command line `<GO>`, market status, NY/LDN/TKY clocks, bot
heartbeat, PAPER badge) → `FnBar` (function tabs with numbers; Alt+1..7 or the
command line) → page → `StatusBar` (scrolling tape, API latency, data as-of,
regime). The command line accepts tickers (`NVDA` → security screen), and
functions: `LP|HOME`, `PORT`, `BLTR|TRADES`, `TOP|NEWS`, `FLOW`, `BOT|ASKB`,
`RISK`, `<TICKER> GP|DES|CN`. `/` focuses it from anywhere.

## Launchpad grid (home)

Desktop 1440×900 first viewport must already read as a full terminal:
KPI strip → [GP equity vs SPY | PORT monitor] → [WEI cross-asset | HEAT
universe | BRIEF intelligence]. Below: [TOP news | FLOW insider | EVTS
earnings], [BOT routines | RISK guards | TICKET manual trade], [WIRE event
stream | BLTR blotter].

## Motion (the cinematic layer)

A layer *on top of* the dense terminal, not a re-skin. Motion carries
meaning or it doesn't ship. Code: `components/motion/**`, the motion
primitives in `components/term/ui.tsx`, the "Cinematic layer" block at the
end of `app/globals.css`. Research: `docs/research/2026-10-13-platform-teardown.md` §D.

Rules
1. **Animate values, never layout** (Bloomberg stability). transform,
   opacity and clip-path only; nothing moves a panel, column or button.
   Every animation's end state equals the static state, and nothing is
   hidden until an animation finishes — a page that never animates (hidden
   tab, reduced motion) reads exactly the same. No confetti, ever; celebrate
   system milestones (a routine finishing, the bell), never trades.
2. **Rolling digits** (`RollingNumber`) for equity, P&L and KPI heroes —
   odometer columns, tabular mono, the caller's formatter (U+2212 minus),
   roll up when the value rose, down when it fell. **Tick flash** (`Flash`)
   is two-phase like AG Grid: hold ≈450 ms, fade ≈900 ms; `glow` adds a
   matching text glow on heroes. A repeat tick restarts it.
3. **Charts draw on** (left→right clip wipe) at first paint and on a
   range / symbol change — never on a refetch or resize. Series ends carry
   a pulsing live head. **Panel header sweep**: a 1 px amber light runs
   the header rule when the panel's `live` stamp moves (fresh data landed).
   Panels assemble once per page (≤ 6 px rise + fade, staggered by row and
   column); HUD corner ticks on hover / focus-within.
4. **Auras**: session aura at the top of the canvas — pre-market amber,
   open cool blue, after-hours dusk orange, overnight indigo, closed grey —
   crossfading over 2.4 s; P&L edge aura at the bottom, green / red with
   today's move (the KPI strip's `todayPnl`, same number), alpha scaled by
   size and capped at 6%. **Focus** (`html[data-focus="1"]`, set while the
   Desk streams or a confirm / approval card is open): chrome bars dim to
   55%, backdrop and auras to 30%, secondary ink in the content steps up.
5. **Ambient backdrop**: raw WebGL (no library), slow domain-warped noise
   in near-black blue with faint amber / cyan currents, sparse drifting
   points, a faint perspective grid on the horizon; ≤ 4% visible contrast,
   z −1 so it reads only through the gaps. Render scale ≤ 0.75 of CSS px,
   ~30 fps, paused on `document.hidden`, one static frame under calm / off,
   CSS-gradient fallback without WebGL.
6. **Boot** once per browser session (`sessionStorage cromaz_booted`):
   ≤ 1.8 s, any key / click skips, real values (bot, agent, session, book;
   API down → OFFLINE in `--alert`), fades into the terminal as the panels
   assemble. **Market bells** at 09:30:00 / 16:00:00 ET on weekdays: a
   2.4 s title card and `window` `CustomEvent("cromaz:bell", {detail:{kind}})`
   (the event fires at every motion level; the card is skipped when off).
7. **Agent-event glows**: `window` `cromaz:agent-event` (detail = Event) →
   an edge pulse colored by severity — 0 info `--cyan`, 1 watch `--warn`,
   2–3 act / breach `--alert`; never `--up` / `--down`. `proposal` (needs
   approval → always `--alert`) pulses twice with corner brackets; `order`
   sends a light along the top and bottom edges. Bursts collapse to one
   glow per 900 ms (the strongest wins).
8. **Levels** — `localStorage["cromaz_motion"]` = `full | calm | off`
   (default full; the OS `prefers-reduced-motion` forces off), toggled by
   `MotionToggle` in the TopBar, mirrored on `html[data-motion]` for CSS;
   JS asks `canAnimate()` (which also says no on a hidden page).
   *full*: everything. *calm*: no ambient / looping motion, no boot, no
   entrances, no edge sweeps; data cues stay (flash, rolling digits, header
   sweep, draw-on, bell card without its sweep). *off*: nothing moves.

Tokens (`:root`, Cinematic layer block; JS mirrors in `motion/settings.ts`)

| token | value | use |
|---|---|---|
| `--ease-out-expo` | `cubic-bezier(.16,1,.3,1)` | arrivals: digits, draw-on, entrances |
| `--ease-out-quart` | `cubic-bezier(.25,1,.5,1)` | sweeps, focus dim, fades |
| `--ease-in-out-sine` | `cubic-bezier(.37,0,.63,1)` | ambient crossfades (auras) |
| `--dur-flash` / `--dur-fade` | 450 / 900 ms | tick flash hold / fade |
| `--dur-roll` | 650 ms | odometer digit |
| `--dur-draw` | 900 ms | chart / sparkline draw-on |
| `--dur-enter` | 520 ms | panel entrance (stagger 60 ms / row, 40 ms / column) |
| `--dur-sweep` | 900 ms | header fresh-data sweep |
| `--bd-base` | `#02050a` | backdrop base |
| `--aura-pre/open/after/overnight/closed` | ≤ 5.5% alpha | session aura tints |

Layers: backdrop z −1 · auras z 38 (under the fn bar) · edge glows z 95
(over the Desk) · bell card z 150 · boot z 200. All `pointer-events: none`
except the boot overlay (click to skip).

## Data endpoints

Existing: `/portfolio/*`, `/positions`, `/trades`, `/news`, `/signals`,
`/regime/today`, `/earnings/upcoming`, `/llm/runs`, `/llm/cost`,
`/routines/next`, `/bot/status`, `/market/recap`, `/company/{t}`, `/memory/{name}`.
Terminal (api/terminal.py): `/terminal/universe`, `/terminal/monitor`,
`/terminal/heatmap`, `/terminal/security/{t}`, `/terminal/risk`,
`/terminal/brief`, `/terminal/wire`.
