"use client";

/**
 * EQS — the screener (Bloomberg EQS × IBKR AI Screener): filter rows over
 * the rule-DSL symbol metrics, weighted rank rows, FULL / HELD universe and
 * four presets → POST /intel/screen → a ranked best-match table (score
 * 0–100). Percent metrics are percentage points (−7 = −7%), as in the DSL.
 * Catalog: GET /rules/metrics (scope "symbol"). Row → /security/{t}.
 */
import { useState, type CSSProperties, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQuery } from "@tanstack/react-query";
import { fmtNum, fmtPx } from "@/lib/format";
import { intel, REFRESH, pp, SCREEN_OPS, type Metric, type ScreenOp, type ScreenReq, type ScreenResp } from "@/lib/intelLab";
import { Bar, Chg, Empty, Panel, Seg } from "@/components/term/ui";
import { SentBar, useHeld } from "@/components/term/feedKit";
import { useCaps } from "@/components/term/useCaps";
import s from "./intel.module.css";

type FRow = { metric: string; op: ScreenOp; value: string };
type RRow = { metric: string; weight: string; direction: "high" | "low" };
type Univ = "FULL" | "HELD";

// ponytail: used only if /rules/metrics is down — ids are the DSL contract.
const FALLBACK: Metric[] = "price day_change_pct pnl_pct from_peak_pct weight_pct rsi14 sma50_gap_pct sma200_gap_pct ret_20d_pct sentiment_24h news_count_24h politician_buys_7d earnings_in_days"
  .split(" ")
  .map((id) => ({ id, label: id, scope: "symbol", unit: id.endsWith("_pct") ? "%" : "", example: 0 }));

const PRESETS: { name: string; universe: Univ; filters: FRow[]; rank: RRow[] }[] = [
  {
    name: "Oversold + politician buying",
    universe: "FULL",
    filters: [
      { metric: "rsi14", op: "<", value: "35" },
      { metric: "politician_buys_7d", op: ">=", value: "1" },
    ],
    rank: [
      { metric: "politician_buys_7d", weight: "2", direction: "high" },
      { metric: "rsi14", weight: "1", direction: "low" },
    ],
  },
  {
    name: "Momentum leaders",
    universe: "FULL",
    filters: [
      { metric: "sma50_gap_pct", op: ">", value: "0" },
      { metric: "sma200_gap_pct", op: ">", value: "0" },
    ],
    rank: [
      { metric: "ret_20d_pct", weight: "2", direction: "high" },
      { metric: "day_change_pct", weight: "1", direction: "high" },
    ],
  },
  {
    name: "Earnings next 7d",
    universe: "FULL",
    filters: [
      { metric: "earnings_in_days", op: ">=", value: "0" },
      { metric: "earnings_in_days", op: "<=", value: "7" },
    ],
    rank: [{ metric: "earnings_in_days", weight: "1", direction: "low" }],
  },
  {
    name: "Negative news on holdings",
    universe: "HELD",
    filters: [
      { metric: "sentiment_24h", op: "<", value: "-0.1" },
      { metric: "news_count_24h", op: ">=", value: "1" },
    ],
    rank: [
      { metric: "sentiment_24h", weight: "2", direction: "low" },
      { metric: "news_count_24h", weight: "1", direction: "high" },
    ],
  },
];

const num = (v: string) => (v.trim() === "" ? NaN : Number(v.replace("−", "-")));

export function ScreenerPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const router = useRouter();
  const held = useHeld();
  const blackoutDays = useCaps().blackout;
  const cat = useQuery({ queryKey: ["rules", "metrics"], queryFn: intel.metrics, refetchInterval: REFRESH.metrics, retry: 1 });
  const metrics = (cat.data?.metrics ?? FALLBACK).filter((m) => m.scope === "symbol");
  const label = (id: string) => metrics.find((m) => m.id === id)?.label ?? id;

  const [filters, setFilters] = useState<FRow[]>(PRESETS[0].filters);
  const [rank, setRank] = useState<RRow[]>(PRESETS[0].rank);
  const [univ, setUniv] = useState<Univ>("FULL");
  const [preset, setPreset] = useState<string | null>(PRESETS[0].name);
  const run = useMutation<ScreenResp, Error, ScreenReq>({ mutationFn: intel.screen });

  const bad = filters.some((f) => !Number.isFinite(num(f.value))) || rank.some((r) => !Number.isFinite(num(r.weight)));
  const edit = <T,>(set: (fn: (a: T[]) => T[]) => void, i: number, patch: Partial<T>) => {
    setPreset(null);
    set((a) => a.map((x, k) => (k === i ? { ...x, ...patch } : x)));
  };
  const submit = () =>
    run.mutate({
      filters: filters.map((f) => ({ metric: f.metric, op: f.op, value: num(f.value) })),
      rank_by: rank.map((r) => ({ metric: r.metric, weight: num(r.weight), direction: r.direction })),
      universe: univ === "HELD" ? "held" : "full",
      limit: 50,
    });
  const load = (p: (typeof PRESETS)[number]) => {
    setFilters(p.filters);
    setRank(p.rank);
    setUniv(p.universe);
    setPreset(p.name);
    run.reset();
  };

  const metricSelect = (value: string, onChange: (v: string) => void) => (
    <select className={`input ${s.sel}`} value={value} onChange={(e) => onChange(e.target.value)} aria-label="Metric">
      {!metrics.some((m) => m.id === value) && <option value={value}>{value}</option>}
      {metrics.map((m) => (
        <option key={m.id} value={m.id}>
          {m.label}
          {m.unit && m.unit !== "%" ? ` (${m.unit})` : m.unit === "%" ? " (pp)" : ""}
        </option>
      ))}
    </select>
  );

  let results: ReactNode;
  if (run.isPending) results = <div className={s.eqsNote}>Screening {univ === "HELD" ? "the book" : "the universe"}…</div>;
  else if (run.isError)
    results = (
      <Empty>
        <span className="alert">Screen failed</span> — {run.error.message}
      </Empty>
    );
  else if (!run.data) results = <Empty>Build a screen or pick a preset, then RUN. Percent metrics are in points (−7 = −7%).</Empty>;
  else if (!run.data.results.length) results = <Empty>No symbols pass all {filters.length} filters. Loosen a threshold or switch the universe.</Empty>;
  else
    results = (
      <table className="tbl">
        <thead>
          <tr>
            <th>#</th>
            <th style={{ textAlign: "left" }}>Sym</th>
            <th>Score</th>
            <th>Price</th>
            <th>Day</th>
            <th>20D</th>
            <th>RSI</th>
            <th title="Mean headline sentiment, 24h (−1…+1)">Sent</th>
            <th title="Politician buys, 7 days">Pol</th>
            <th title="Days to next earnings">Earn</th>
            <th style={{ textAlign: "left" }}>Why</th>
          </tr>
        </thead>
        <tbody>
          {run.data.results.map((r, i) => (
            <tr key={r.symbol} data-href onClick={() => router.push(`/security/${encodeURIComponent(r.symbol)}`)} title={[r.name, r.sector].filter(Boolean).join(" · ")}>
              <td className="dim">{i + 1}</td>
              <td className="txt">
                <span className="tkr" style={held.has(r.symbol) ? { color: "var(--blue)" } : undefined}>
                  {r.symbol}
                </span>
              </td>
              <td>
                <span className={s.score}>
                  <Bar value={r.score} max={100} width={44} height={5} color="var(--cyan)" />
                  <span>{fmtNum(r.score, 0)}</span>
                </span>
              </td>
              <td>{fmtPx(r.price)}</td>
              <td>
                <Chg value={pp(r.day_pct)} />
              </td>
              <td>
                <Chg value={pp(r.ret_20d)} digits={1} />
              </td>
              <td>{fmtNum(r.rsi14, 0)}</td>
              <td>
                <span className={s.score}>
                  <SentBar v={r.sentiment} />
                  <span className="dim">{fmtNum(r.sentiment, 2)}</span>
                </span>
              </td>
              <td>{r.politician_buys ? r.politician_buys : <span className="dim">0</span>}</td>
              <td>
                {r.earnings_in_days == null ? (
                  <span className="dim">—</span>
                ) : (
                  <span className={r.earnings_in_days >= 0 && r.earnings_in_days <= blackoutDays ? "warn" : undefined}>{r.earnings_in_days}d</span>
                )}
              </td>
              <td className="txt">
                <span className={s.reasons} title={r.reasons.join(" · ")}>
                  {r.reasons.slice(0, 3).map((x) => (
                    <span key={x} className={s.reason}>
                      {x}
                    </span>
                  ))}
                  {r.reasons.length > 3 && <span className="dim num">+{r.reasons.length - 3}</span>}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    );

  return (
    <Panel
      code="EQS"
      title="Equity screen"
      sub={run.data ? `${run.data.matched ?? run.data.results.length} matched · top ${run.data.results.length} · ${univ === "HELD" ? "held" : "full universe"}` : preset ?? "custom"}
      actions={<Seg options={["FULL", "HELD"] as Univ[]} value={univ} onChange={(v) => {
        setUniv(v);
        setPreset(null);
      }} label="Universe" />}
      className={className}
      style={style}
      flush
      testId="panel-screener"
    >
      <div className={s.eqs}>
        <div className={s.presets}>
          {PRESETS.map((p) => (
            <button key={p.name} type="button" className={`${s.preset}${preset === p.name ? ` ${s.presetOn}` : ""}`} onClick={() => load(p)}>
              {p.name}
            </button>
          ))}
        </div>

        <div className={s.builder}>
          {filters.map((f, i) => (
            <div key={i} className={s.bRow}>
              <span className={s.bKey}>{i === 0 ? "WHERE" : "AND"}</span>
              {metricSelect(f.metric, (v) => edit(setFilters, i, { metric: v }))}
              <select className={`input ${s.op}`} value={f.op} onChange={(e) => edit(setFilters, i, { op: e.target.value as ScreenOp })} aria-label="Operator">
                {SCREEN_OPS.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
              <input
                className={`input ${s.val}${Number.isFinite(num(f.value)) ? "" : ` ${s.invalid}`}`}
                value={f.value}
                inputMode="decimal"
                aria-label={`Value for ${label(f.metric)}`}
                onChange={(e) => edit(setFilters, i, { value: e.target.value })}
              />
              <button type="button" className={s.x} onClick={() => {
                  setPreset(null);
                  setFilters((a) => a.filter((_, k) => k !== i));
                }} aria-label="Remove filter">
                ×
              </button>
            </div>
          ))}
          {rank.map((r, i) => (
            <div key={`r${i}`} className={s.bRow}>
              <span className={s.bKey}>{i === 0 ? "RANK" : "THEN"}</span>
              {metricSelect(r.metric, (v) => edit(setRank, i, { metric: v }))}
              <Seg options={["high", "low"] as const} value={r.direction} onChange={(v) => edit(setRank, i, { direction: v })} label="Prefer" />
              <input
                className={`input ${s.val}${Number.isFinite(num(r.weight)) ? "" : ` ${s.invalid}`}`}
                value={r.weight}
                inputMode="decimal"
                title="Weight"
                aria-label={`Weight for ${label(r.metric)}`}
                onChange={(e) => edit(setRank, i, { weight: e.target.value })}
              />
              <button type="button" className={s.x} onClick={() => {
                  setPreset(null);
                  setRank((a) => a.filter((_, k) => k !== i));
                }} aria-label="Remove rank">
                ×
              </button>
            </div>
          ))}
          <div className={s.bFoot}>
            <button type="button" className="btn" onClick={() => {
                setPreset(null);
                setFilters((a) => [...a, { metric: metrics[0]?.id ?? "price", op: ">", value: "0" }]);
              }}>
              + Filter
            </button>
            <button type="button" className="btn" onClick={() => {
                setPreset(null);
                setRank((a) => [...a, { metric: metrics[0]?.id ?? "price", weight: "1", direction: "high" }]);
              }}>
              + Rank
            </button>
            {cat.isError && <span className="dim">catalog offline — using DSL ids</span>}
            <button type="button" className="btn primary" style={{ marginLeft: "auto" }} disabled={bad || run.isPending} onClick={submit}>
              {run.isPending ? "Running…" : "Run ▸"}
            </button>
          </div>
        </div>

        <div className={s.eqsResults}>{results}</div>
      </div>
    </Panel>
  );
}
