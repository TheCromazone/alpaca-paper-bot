// INTL + LAB client: types mirror the /intel and /lab contract
// (docs/superpowers/specs/2026-10-14-agentic-cinematic-design.md §C, §D).
//
// Units: every `*_pct` / `*_pts` field is in percent POINTS (−7 = −7%), the
// same convention as the rule DSL. Unsuffixed: attribution `weight` and
// `by_source.win_rate` are points too; backtest `stats.win_rate` is a 0..1
// fraction (bot/intel.py, bot/lab.py).
import { get, post } from "@/lib/api";

// ── /intel ───────────────────────────────────────────────────────────────

export type Digest = {
  as_of: string | null;
  session?: string;
  equity: number | null;
  day_pnl: number | null;
  day_pnl_pct: number | null;
  spy_day_pct: number | null;
  vs_spy_pts: number | null;
  top_driver: { symbol: string; pnl_usd: number; pct: number | null } | null;
  top_mover: { symbol: string; day_pct: number } | null;
  upcoming: { symbol: string; date: string; time_of_day: string | null; days: number }[];
  inception: { bot_pct: number; spy_pct: number; alpha_pts: number } | null;
  headline: string;
  bullets: string[];
};

export type SectorAttr = {
  sector: string;
  weight: number | null; // null on the server's "Trading (closed / resized)" residual row
  return_pct: number | null;
  bench_symbol: string | null;
  bench_return_pct: number | null;
  allocation: number;
  selection: number;
  total: number;
};

export type Attribution = {
  window_days: number;
  totals: { pnl: number | null; return_pct: number | null; spy_return_pct: number | null };
  by_sector: SectorAttr[];
  by_source: { source: string; trades: number; realized_pnl: number; win_rate: number | null }[];
  by_sleeve: { sleeve: string; trades: number; realized_pnl: number; unrealized_pnl: number }[];
};

export type DriftStatus = "ok" | "watch" | "breach";
export type DriftCheck = { id: string; title: string; status: DriftStatus; severity: number; detail: string; symbols: string[] };
export type Drift = { as_of: string; checks: DriftCheck[] };

export type TimelineItem = { lane: string; at: string; date?: string; all_day?: boolean; title: string; symbol?: string | null; severity: number; detail?: string | null };
export type Timeline = { lanes: { id: string; label: string }[]; items: TimelineItem[] };

export const SCREEN_OPS = ["<", "<=", ">", ">=", "==", "!="] as const;
export type ScreenOp = (typeof SCREEN_OPS)[number];
export type ScreenFilter = { metric: string; op: ScreenOp; value: number };
export type ScreenRank = { metric: string; weight: number; direction: "high" | "low" };
export type ScreenReq = { filters: ScreenFilter[]; rank_by?: ScreenRank[]; limit?: number; universe?: "full" | "held" };
export type ScreenRow = {
  symbol: string;
  name: string | null;
  sector: string | null;
  score: number;
  price: number | null;
  day_pct: number | null;
  ret_20d: number | null;
  rsi14: number | null;
  sentiment: number | null;
  politician_buys: number | null;
  earnings_in_days: number | null;
  reasons: string[];
};
export type ScreenResp = { filters_used: unknown[]; matched?: number; results: ScreenRow[] };

export type Metric = { id: string; label: string; scope: "symbol" | "portfolio"; unit: string; example: number | string };
export type MetricCatalog = { metrics: Metric[]; ops: string[] };

// ── /lab ─────────────────────────────────────────────────────────────────

export type LabRun = {
  id: number;
  routine: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  tool_calls: number;
  has_transcript: boolean;
};

/** One LLMRun.transcript entry (or a tool_trace fallback, which lacks result/text/at). */
export type Step = {
  i: number;
  turn?: number;
  kind: "text" | "tool";
  at?: string | null;
  name?: string;
  args?: unknown;
  ok?: boolean;
  ms?: number;
  result?: string | null;
  error?: string | null;
  text?: string | null;
};

/** Trade rows as the API serializes them (bot/db.py Trade); `symbol` or `ticker`. */
export type ReplayTrade = {
  id?: number;
  symbol?: string;
  ticker?: string;
  side: string;
  qty?: number | null;
  price?: number | null;
  notional?: number | null;
  status?: string | null;
  submitted_at?: string | null;
  filled_at?: string | null;
};

export type BookPosition = { symbol?: string; ticker?: string; qty?: number | null; market_value?: number | null; value?: number | null };

export type Outcome = { symbol: string; side: string; price_then: number | null; price_now: number | null; change_pct: number | null; days: number | null };

export type Replay = {
  run: LabRun & { summary?: string | null; error?: string | null; model?: string | null };
  steps: Step[];
  trades: ReplayTrade[];
  book_before: { equity: number | null; cash: number | null; positions: BookPosition[] | Record<string, unknown> | null } | null;
  outcomes: Outcome[];
  /** Orders the run queued for approval instead of placing (APPROVE mode). */
  proposals?: { id: number; symbol: string; side: string; status: string; created_at: string | null; est_price: number | null }[];
};

export type StrategyType = "buy_hold" | "sma_cross" | "rsi_reversion" | "politician_follow" | "rule";
export type BacktestReq = {
  strategy: { type: StrategyType } & Record<string, unknown>;
  start?: string;
  end?: string;
  symbols?: string[];
  capital?: number;
};
export type BacktestStats = {
  total_return_pct: number | null;
  cagr_pct: number | null;
  max_drawdown_pct: number | null;
  sharpe: number | null;
  win_rate: number | null;
  trades: number;
  expectancy_pct: number | null;
  spy_return_pct: number | null;
};
export type BacktestResp = {
  equity_curve: { date: string; equity: number; benchmark: number | null }[];
  stats: BacktestStats;
  trades: { symbol: string; entry_date: string; exit_date: string | null; return_pct: number | null }[];
  notes?: string[];
};

export type Sleeve = {
  sleeve: string;
  trades: number;
  buys: number;
  sells: number;
  realized_pnl: number;
  unrealized_pnl: number;
  open_lots: number;
  curve: { date: string; value: number }[];
};

// ── fetchers ─────────────────────────────────────────────────────────────

export const intel = {
  digest: () => get<Digest>("/intel/digest"),
  attribution: (days: number) => get<Attribution>(`/intel/attribution?days=${days}`),
  drift: () => get<Drift>("/intel/drift"),
  timeline: (days = 21) => get<Timeline>(`/intel/timeline?days=${days}`),
  screen: (req: ScreenReq) => post<ScreenResp>("/intel/screen", req),
  metrics: () => get<MetricCatalog>("/rules/metrics"),
};

export const lab = {
  runs: (limit = 60) => get<{ runs: LabRun[] }>(`/lab/runs?limit=${limit}`),
  replay: (id: number) => get<Replay>(`/lab/runs/${id}/replay`),
  backtest: (req: BacktestReq) => post<BacktestResp>("/lab/backtest", req),
  sleeves: () => get<{ sleeves: Sleeve[] }>("/lab/sleeves"),
};

/** Recommended TanStack refetch intervals (screen + backtest are on-demand mutations). */
export const REFRESH = {
  digest: 60_000,
  drift: 300_000,
  attribution: 300_000,
  timeline: 300_000,
  runs: 60_000,
  sleeves: 300_000,
  metrics: 3_600_000,
} as const;

// ── units ────────────────────────────────────────────────────────────────

/** Percent points → the fraction `Chg` / `fmtChg` take (−7 → −0.07). */
export const pp = (v: number | null | undefined) => (v == null || !Number.isFinite(v) ? null : v / 100);

/** Signed points with U+2212: "+0.42pp". */
export const fmtPP = (v: number | null | undefined, d = 2) =>
  v == null || !Number.isFinite(v) ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}pp`;

/** Calendar day "YYYY-MM-DD" of a bare date or an ISO instant, never shifted
 *  through a zone for date-only values (midnight-UTC dates stay themselves). */
export const dayKey = (s: string) =>
  /^\d{4}-\d{2}-\d{2}$/.test(s) || /T00:00:00(\.0+)?(\+00:00|Z)$/.test(s) ? s.slice(0, 10) : ET_KEY.format(new Date(s));
const ET_KEY = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });
