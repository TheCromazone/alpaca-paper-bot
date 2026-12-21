# Dashboard chat agent ("the Desk") — design

Date: 2026-09-14

## Goal

An agentic chat drawer inside the trading dashboard, powered by the local
Ollama model `qwen3.8:27b`, that can:

- answer questions about the bot and the book (what ran, why we own X, P/L,
  regime, upcoming earnings, insider flow, news),
- look things up (news search, page fetch, company profile, live quotes),
- render visualizations inline (equity vs SPY, ticker price, position P/L,
  sector weights, ad-hoc series),
- make real-time changes with an explicit confirmation card: place a manual
  trade, move the risk-appetite dial, set a trailing stop, cancel an order,
  append a research note, edit `strategy.md`, or fire a routine now.

Same shape as the Sleeper "Booth" in the fantasy-football repo (Ollama
tool-calling, SSE events, confirm cards for writes), but the agent lives in
Python inside the FastAPI process because every tool it needs is already
Python: `bot/llm/tools.py` handlers, `bot.manual_trade`, `bot.risk`,
`bot.llm.memory`, the SQLite models, and the Alpaca client.

## Non-goals

- Replacing the scheduled routines' provider (they stay on Codex OAuth /
  Anthropic). The Desk is a separate, local, $0 model.
- Server-side chat history. Sessions live in API-process memory; the drawer
  persists its rendered transcript in `localStorage`. Restarting the API
  starts a fresh model context; the user still sees the old transcript.
- Toggling `.env` flags (`DRY_RUN`, `LLM_ROUTINES_ENABLED`) — those need a
  process restart and are out of scope for a chat tool.

## Architecture

```
ChatDock (Next.js drawer) ──POST /chat (SSE)──▶ api/main.py ──▶ bot/llm/chat_agent.py
        ▲   invalidate / navigate / chart events        │                │
        └──────────────────────────────────────────────┘        ┌───────┴────────┐
                                                          bot/llm/chat_tools.py  bot/llm/ollama_client.py
                                                          (registry, trust boundary)  (streaming /api/chat)
```

### `bot/llm/ollama_client.py`

Thin streaming client for `POST {OLLAMA_URL}/api/chat` with `tools`,
`think: true`, `options.num_ctx`. Yields text / thinking deltas through
callbacks, collects `tool_calls`, and returns the assistant message in
Ollama-native form so it can be appended to the session verbatim. Honors a
`threading.Event` cancel flag between stream lines. `list_models()` for the
drawer's model picker.

### `bot/llm/chat_tools.py`

The chat registry. Each entry: `name`, `description`, `parameters` (JSON
schema), `run(args, ctx)`, `label(args)`, and for writes `write=True` plus
`describe(args) -> str` (validates and returns the confirmation text).

Read tools reuse `bot/llm/tools.py` handlers where the caps fit
(`get_quotes`, `get_performance_stats`, `get_market_regime`,
`get_upcoming_earnings`, `get_politician_trades`, `read_memory`,
`list_open_orders`, `web_search`). Chat-specific reads: `get_bot_status`,
`get_portfolio` (positions + thesis), `get_recent_trades`, `get_llm_runs`,
`get_recent_news` (higher cap than the routine version), `get_signals`,
`get_equity_history`, `get_price_history`, `get_job_runs`,
`lookup_company`, `fetch_page`.

Render/UI tools: `show_chart` builds the series server-side (so the model
never hand-types data points), emits a `chart` event, and returns a digest;
`open_page` emits a `navigate` event.

Write tools (confirm-gated): `place_trade` → `bot.manual_trade.manual_trade`;
`set_risk_appetite` → `set_setting`; `set_trailing_stop` and `cancel_order`
→ the existing handlers; `append_research_note` → `memory.append`;
`edit_strategy` → guarded find/replace or append on `memory/strategy.md`
with a `.bak`; `run_routine` → `bot.llm.runner.run_routine` in a daemon
thread. Every write sets `ctx.changed` so the drawer invalidates all
TanStack queries when the stream ends.

All caps stay in handler code (the existing trust boundary); the chat
prompt only describes them.

### `bot/llm/chat_agent.py`

`ChatSession` (id, model, Ollama-native messages, pending write). `run()`
drives the loop: model turn → dispatch reads immediately → on the first
write tool, validate via `describe`, stash it as `pending`, emit `confirm`,
and return. `resolve_pending(approved)` runs or declines it, finishes any
remaining calls from that turn, and re-enters `run()`. Ceiling of
`CHAT_MAX_STEPS` turns.

The system prompt is rebuilt per request from live state: date, DRY_RUN,
routine provider/model, appetite dial + effective caps, regime, equity /
cash / position count, next routine, last run summary, routine schedule,
hard invariants, and the full `strategy.md` (6 KB).

### `api/main.py`

- `GET /chat/status` → Ollama reachability, model list, default model.
- `POST /chat {sid?, model?, text}` → SSE stream.
- `POST /chat/confirm {sid, id, approved}` → SSE stream.

SSE bridging: the agent runs in a worker thread; events cross to the async
generator via `loop.call_soon_threadsafe` + `asyncio.Queue`. The generator
pings every second and sets the cancel flag when the client disconnects.

Events: `sid`, `text`, `thinking`, `tool` (start/done/error), `confirm`,
`chart`, `navigate`, `invalidate`, `error`, `done`.

### Dashboard

- `lib/chat.ts` — event types + `streamChat()` (fetch + ReadableStream,
  AbortController).
- `components/ChatDock.tsx` — floating pill + right-side drawer mounted in
  `layout.tsx`: model picker, transcript (user / assistant markdown-lite /
  collapsible thinking / tool chips / confirm cards / charts), quick chips,
  autosizing textarea, Send/Stop. Transcript + sid in `localStorage`.
  `invalidate` → `queryClient.invalidateQueries()`; `navigate` →
  `router.push`.
- `components/ChatChart.tsx` — recharts line/bar from the chart spec, using
  the existing color tokens.
- Styles appended to `globals.css` (`.chat-*`).

## Error handling

- Ollama down → `/chat/status` reports it; the drawer shows a red dot and a
  hint (`ollama serve`); `/chat` returns a 503 with the same message.
- `ToolError` inside a handler → `tool` error event + error result to the
  model (it re-thinks). Unexpected exceptions → logged, `error` event, stream
  ends with `done`.
- Client abort → cancel flag → the Ollama stream is closed; partial
  assistant text is still appended to the session so the context stays
  coherent.
- Write `describe` failures return an error result without a card.

## Testing

- `tests/test_chat_agent.py` — fake Ollama turns drive the loop with a fake
  registry: read tool runs immediately, write tool pauses with `confirm`,
  `resolve_pending(True)` runs it and the loop finishes; declined path
  returns the "declined" result. Plus registry-shape checks (Ollama tool
  format, every write has `describe`) and `edit_strategy` validation on a
  temp file.
- Manual: boot API + dashboard, ask the Desk "what did the bot do today?",
  "chart equity vs SPY", and "set appetite to cautious" (confirm card).
