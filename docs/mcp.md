# CROMAZ over MCP

`python -m bot.mcp_server` runs the bot as a stdio [Model Context Protocol](https://modelcontextprotocol.io)
server named **cromaz**. Any MCP client (Claude Code, Claude Desktop, Codex) can then read the
book, the routines and the research lab, and **propose** trades. It cannot place one: every
proposal waits in the dashboard's approval queue until you approve it.

## Register it

Everything below uses the live checkout as the repo root. Adjust the path if yours differs.

- command: `C:\Users\matth\OneDrive\Documents\alpaca paper trading\.venv\Scripts\python.exe`
- args: `["-m", "bot.mcp_server"]`
- working directory: the repo root. Not every client has a `cwd` setting, so also set
  `PYTHONPATH` to the repo root. Python can then import `bot` from any directory.

**Claude Code** (user scope, all projects):

```bash
claude mcp add cromaz --scope user \
  -e PYTHONPATH="C:\Users\matth\OneDrive\Documents\alpaca paper trading" \
  -- "C:\Users\matth\OneDrive\Documents\alpaca paper trading\.venv\Scripts\python.exe" -m bot.mcp_server
```

To register it for one project only, put this in the project's `.mcp.json`:

```json
{
  "mcpServers": {
    "cromaz": {
      "type": "stdio",
      "command": "C:\\Users\\matth\\OneDrive\\Documents\\alpaca paper trading\\.venv\\Scripts\\python.exe",
      "args": ["-m", "bot.mcp_server"],
      "env": { "PYTHONPATH": "C:\\Users\\matth\\OneDrive\\Documents\\alpaca paper trading" }
    }
  }
}
```

**Claude Desktop**: add the same `cromaz` entry, without `"type"`, under `mcpServers` in
`%APPDATA%\Claude\claude_desktop_config.json`, then restart the app.

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.cromaz]
command = 'C:\Users\matth\OneDrive\Documents\alpaca paper trading\.venv\Scripts\python.exe'
args = ["-m", "bot.mcp_server"]
env = { PYTHONPATH = 'C:\Users\matth\OneDrive\Documents\alpaca paper trading' }
```

Smoke test without a client. The server prints one JSON line per request to stdout and logs to stderr:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | .venv/Scripts/python -m bot.mcp_server
```

## Same DB, same .env

The server imports the bot's own modules. It reads the same `.env` (from the repo root, whatever
the working directory) and the same `data/trading.db` as the scheduler, API and dashboard. Its
answers are the bot's live state. It starts no scheduler, API or job. On start it runs
`init_db()`, the same idempotent schema check the bot runs.

Most tools only read the local DB. Some call out to other services, just as they do on the Desk:
`get_portfolio`, `get_quotes`, `get_market_snapshot`, `list_open_orders` and `review_trade` call
Alpaca (reads only), and `web_search`, `fetch_page` and `lookup_company` fetch from the web.

## What it can do

- **Read**: every non-write Desk tool, with the same names and argument schemas. That covers bot
  status, the portfolio, quotes, trades, routine runs, performance, regime, the market tape, news,
  politician/13F signals, earnings, memory files, equity/price history, jobs, open orders, company
  lookup, web search, the agent activity ledger, the proposal queue, rules, intel (digest,
  attribution, drift, timeline, screener) and the lab (`replay_run`, `run_backtest`, `get_sleeves`).
- **`review_trade`**: what-if. Runs a buy or sell through every cap without placing it. Returns
  post-trade weights, stop/cut prices and P/L at each, or the rule that blocks it.
- **`propose_trade`** `{side, symbol, notional_usd | qty, thesis}`. The thesis must be at least
  120 characters. The tool calls the same `tools.py` order handler the routines use, as source
  `mcp` with queueing forced. Every cap runs now, and a refusal comes back as a tool error. The
  handler stops before its first broker call and parks the order as a **pending proposal**. A buy
  takes `notional_usd`. A sell takes `qty` (shares or `"all"`), and its thesis becomes the exit
  reason.

## What it cannot do

- Place, cancel or modify orders. Approve or decline proposals. Change the risk dial, PAUSE,
  approval modes, rules, stops or `strategy.md`. Fire routines. None of the Desk's
  confirm-gated write tools is exposed, and neither are its two UI tools (`show_chart`,
  `open_page`).
- Get a proposal past the approval step. **You approve on the CROMAZ dashboard** (the agent
  approvals panel, or `approve_proposal` on the Desk). Approval re-runs every cap against a fresh
  snapshot. Unapproved proposals expire at the 16:00 ET close.
- Propose while the agent is PAUSED or outside the regular session. The order handler refuses
  both, as it does for routines.

Each proposal records a `proposal` event with source `mcp` in the activity ledger, so it shows
up on the Wire and in notifications. A trade placed from an approved MCP proposal goes to the
`mcp` sleeve in `/lab/sleeves`.

## Protocol notes

The server implements JSON-RPC 2.0 by hand over newline-delimited stdio, with no `mcp` package.
It supports `initialize` (and echoes the client's protocol version), `notifications/initialized`,
`ping`, `tools/list` and `tools/call`. Tool results come back as one JSON text content block. A
tool failure, such as a cap refusal or bad arguments, is a result with `isError: true` so the
client's model can read it and adjust. An unknown tool or method is a JSON-RPC error.

Text the client's model reads through the news, web and memory tools is untrusted. The approval
step is the barrier between that text and the broker.
