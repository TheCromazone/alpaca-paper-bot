"use client";

/**
 * BTST — backtests (Composer / TrendSpider tiles): pick a strategy and its
 * parameters, a date range, optional symbols and starting capital →
 * POST /lab/backtest → equity curve vs SPY (both rebased to 0%, lead/lag
 * band, drawdown sub-pane — the GP chart), stat tiles and the trade list.
 * Daily bars only; see the caveat line under the chart.
 */
import { useState, type CSSProperties, type ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { fmtDay, fmtNum, fmtUSD, tone } from "@/lib/format";
import { lab, pp, fmtPP, type BacktestReq, type BacktestResp, type StrategyType } from "@/lib/intelLab";
import { Chg, Empty, Panel } from "@/components/term/ui";
import { TimeSeriesChart, type TSSeries } from "@/components/term/TimeSeriesChart";
import { Tkr } from "@/components/term/feedKit";
import s from "./lab.module.css";

type Param = { key: string; label: string; def: string; title?: string };
const TYPES: { value: StrategyType; label: string; params: Param[] }[] = [
  { value: "buy_hold", label: "Buy & hold", params: [] },
  {
    value: "sma_cross",
    label: "SMA cross",
    params: [
      { key: "fast", label: "Fast", def: "20", title: "Fast moving-average length, sessions" },
      { key: "slow", label: "Slow", def: "50", title: "Slow moving-average length, sessions" },
    ],
  },
  {
    value: "rsi_reversion",
    label: "RSI reversion",
    params: [
      { key: "buy_below", label: "Buy <", def: "30", title: "Enter when RSI(14) falls below" },
      { key: "sell_above", label: "Sell >", def: "70", title: "Exit when RSI(14) rises above" },
    ],
  },
  {
    value: "politician_follow",
    label: "Politician follow",
    params: [
      { key: "hold_days", label: "Hold d", def: "30", title: "Days to hold after each disclosed buy" },
      { key: "min_amount", label: "Min $", def: "15000", title: "Smallest disclosed amount to follow" },
    ],
  },
  { value: "rule", label: "Rule (DSL)", params: [] },
];
const RULE_DEFAULT = '{"all":[{"metric":"rsi14","op":"<","value":30},{"metric":"sma200_gap_pct","op":">","value":0}]}';

const AMBER = "var(--amber)";
const SPX = "#b9c2cc";
const num = (v: string) => (v.trim() === "" ? NaN : Number(v));

export function BacktestPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const [type, setType] = useState<StrategyType>("sma_cross");
  const [params, setParams] = useState<Record<string, string>>({});
  const [rule, setRule] = useState(RULE_DEFAULT);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [symbols, setSymbols] = useState("");
  const [capital, setCapital] = useState("100000");
  const bt = useMutation<BacktestResp, Error, BacktestReq>({ mutationFn: lab.backtest });

  const spec = TYPES.find((t) => t.value === type) ?? TYPES[0];
  const pv = (p: Param) => params[`${type}.${p.key}`] ?? p.def;

  // validate → request (null + reason when the form can't run)
  let req: BacktestReq | null = null;
  let why = "";
  const strategy: BacktestReq["strategy"] = { type };
  for (const p of spec.params) {
    const v = num(pv(p));
    if (!Number.isFinite(v)) why = `${p.label} must be a number`;
    strategy[p.key] = v;
  }
  if (type === "rule") {
    try {
      strategy.condition = JSON.parse(rule);
    } catch {
      why = "Rule condition is not valid JSON";
    }
  }
  const cap = num(capital);
  if (!(cap > 0)) why = "Capital must be positive";
  if (start && end && start >= end) why = "Start must be before end";
  const syms = symbols
    .toUpperCase()
    .split(/[\s,]+/)
    .filter(Boolean);
  if (!why) req = { strategy, capital: cap, ...(start ? { start } : {}), ...(end ? { end } : {}), ...(syms.length ? { symbols: syms } : {}) };

  let out: ReactNode;
  if (bt.isPending) out = <div className={s.pending}>Simulating {spec.label.toLowerCase()} on daily closes…</div>;
  else if (bt.isError)
    out = (
      <Empty>
        <span className="alert">Backtest failed</span> — {bt.error.message}
      </Empty>
    );
  else if (!bt.data) out = <Empty>Choose a strategy and RUN. Leave dates blank for the server&apos;s default window and symbols blank for the universe.</Empty>;
  else if (bt.data.equity_curve.length < 2) out = <Empty>The backtest returned no equity curve — no price history in that window.</Empty>;
  else out = <Result r={bt.data} type={type} capital={cap} />;

  return (
    <Panel
      code="BTST"
      title="Backtest"
      sub={bt.data ? `${spec.label} · ${bt.data.stats.trades} trades` : "daily bars · simulated, not traded"}
      className={className}
      style={style}
      flush
      testId="panel-backtest"
    >
      <div className={s.bt}>
        <form
          className={s.form}
          onSubmit={(e) => {
            e.preventDefault();
            if (req) bt.mutate(req);
          }}
        >
          <label className={s.f}>
            <span>Strategy</span>
            <select className="input" value={type} onChange={(e) => setType(e.target.value as StrategyType)}>
              {TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
          {spec.params.map((p) => (
            <label key={p.key} className={`${s.f} ${s.fNum}`} title={p.title}>
              <span>{p.label}</span>
              <input
                className={`input${Number.isFinite(num(pv(p))) ? "" : ` ${s.invalid}`}`}
                inputMode="decimal"
                value={pv(p)}
                onChange={(e) => setParams((x) => ({ ...x, [`${type}.${p.key}`]: e.target.value }))}
              />
            </label>
          ))}
          <label className={s.f}>
            <span>Start</span>
            <input className="input" type="date" value={start} onChange={(e) => setStart(e.target.value)} />
          </label>
          <label className={s.f}>
            <span>End</span>
            <input className="input" type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
          </label>
          <label className={`${s.f} ${s.fWide}`}>
            <span>Symbols</span>
            <input className="input" placeholder="universe" value={symbols} onChange={(e) => setSymbols(e.target.value)} spellCheck={false} />
          </label>
          <label className={`${s.f} ${s.fNum}`}>
            <span>Capital $</span>
            <input className={`input${cap > 0 ? "" : ` ${s.invalid}`}`} inputMode="decimal" value={capital} onChange={(e) => setCapital(e.target.value)} />
          </label>
          <button type="submit" className={`btn primary ${s.go}`} disabled={!req || bt.isPending} title={why || undefined}>
            {bt.isPending ? "Running…" : "Run ▸"}
          </button>
          {type === "rule" && (
            <label className={`${s.f} ${s.fRule}`}>
              <span>Condition · daily-data subset of the rule DSL</span>
              <textarea className={`input ${s.rule}${why.startsWith("Rule") ? ` ${s.invalid}` : ""}`} value={rule} onChange={(e) => setRule(e.target.value)} spellCheck={false} rows={2} />
            </label>
          )}
          {why && <span className={s.why}>{why}</span>}
        </form>
        {out}
      </div>
    </Panel>
  );
}

function Result({ r, type, capital }: { r: BacktestResp; type: StrategyType; capital: number }) {
  const c = r.equity_curve;
  const e0 = c[0].equity;
  const b0 = c.find((p) => p.benchmark != null)?.benchmark ?? null;
  const dates = c.map((p) => p.date.slice(0, 10));
  const strat = c.map((p) => (e0 ? p.equity / e0 - 1 : null));
  const spy = c.map((p) => (p.benchmark == null || !b0 ? null : p.benchmark / b0 - 1));
  const dd: number[] = [];
  let peak = -Infinity;
  for (const p of c) {
    peak = Math.max(peak, p.equity);
    dd.push(peak > 0 ? p.equity / peak - 1 : 0);
  }
  const series: TSSeries[] = [
    { id: "strat", label: "Strategy", data: strat, color: AMBER, width: 1.6 },
    { id: "spy", label: "S&P 500 · SPY", data: spy, color: SPX, width: 1.15 },
  ];
  const st = r.stats;
  const vs = st.total_return_pct != null && st.spy_return_pct != null ? st.total_return_pct - st.spy_return_pct : null;
  const win = st.win_rate == null ? null : st.win_rate * 100;
  const last = c[c.length - 1];

  return (
    <>
      <div className={s.tiles}>
        <Tile label="Total" sub={`${fmtUSD(e0)} → ${fmtUSD(last.equity)}`}>
          <Chg value={pp(st.total_return_pct)} />
        </Tile>
        <Tile label="CAGR">
          <Chg value={pp(st.cagr_pct)} />
        </Tile>
        <Tile label="Max DD">
          <Chg value={pp(st.max_drawdown_pct)} />
        </Tile>
        <Tile label="Sharpe" sub="daily, annualized">
          <span className={tone(st.sharpe)}>{fmtNum(st.sharpe, 2)}</span>
        </Tile>
        <Tile label="Win rate">{win == null ? "—" : `${fmtNum(win, 0)}%`}</Tile>
        <Tile label="Trades">{st.trades}</Tile>
        <Tile label="Expectancy" sub="avg return / trade">
          <Chg value={pp(st.expectancy_pct)} />
        </Tile>
        <Tile label="vs SPY" sub={<>SPY <Chg value={pp(st.spy_return_pct)} /></>} lead>
          <span className={tone(vs)}>{fmtPP(vs)}</span>
        </Tile>
      </div>
      <div className={s.chart}>
        <TimeSeriesChart
          dates={dates}
          series={series}
          band={{ a: "strat", b: "spy", opacity: 0.18 }}
          kind="pct"
          valueAxis="left"
          tagPlacement="axis"
          legend="hover"
          legendExtra={(i) => [{ label: "Equity", value: `$${fmtNum(c[i].equity, 0)}` }]}
          sub={{ label: "Drawdown from peak", kind: "area", data: dd, color: "var(--down)", ratio: 0.22, note: `${fmtDay(dates[0])} → ${fmtDay(dates[dates.length - 1])} · ${dates.length} sessions · ${fmtUSD(capital)} start` }}
        />
      </div>
      <div className={s.caveat}>
        Simulated on daily closes — slippage and fees are not modeled.
        {type === "politician_follow" && " Politician trades enter on the disclosure date, not the trade date (PTRs are filed up to 45 days late)."}
        {type === "rule" && " Only the daily-data subset of the rule DSL applies (no held-position metrics)."} Past results are not a forecast.
        {r.notes?.map((n) => (
          <span key={n} className={s.noteLine}>
            {n}
          </span>
        ))}
      </div>
      <div className={s.btTrades}>
        {!r.trades.length ? (
          <Empty>No trades — the strategy never triggered in this window.</Empty>
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th style={{ textAlign: "left" }}>Sym</th>
                <th>Entry</th>
                <th>Exit</th>
                <th>Days</th>
                <th>Return</th>
              </tr>
            </thead>
            <tbody>
              {r.trades.map((t, i) => {
                const days = t.exit_date ? Math.round((Date.parse(t.exit_date.slice(0, 10)) - Date.parse(t.entry_date.slice(0, 10))) / 86_400_000) : null;
                return (
                  <tr key={`${t.symbol}-${t.entry_date}-${i}`}>
                    <td className="txt">
                      <Tkr t={t.symbol} />
                    </td>
                    <td>{fmtDay(t.entry_date.slice(0, 10))}</td>
                    <td>{t.exit_date ? fmtDay(t.exit_date.slice(0, 10)) : <span className="pill">open</span>}</td>
                    <td className="dim">{days ?? "—"}</td>
                    <td>
                      <Chg value={pp(t.return_pct)} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </>
  );
}

function Tile({ label, sub, lead, children }: { label: string; sub?: ReactNode; lead?: boolean; children: ReactNode }) {
  return (
    <div className={`${s.tile}${lead ? ` ${s.tileLead}` : ""}`}>
      <span className={s.tileLabel}>{label}</span>
      <span className={`num ${s.tileVal}`}>{children}</span>
      {sub && <span className={`num ${s.tileSub}`}>{sub}</span>}
    </div>
  );
}
