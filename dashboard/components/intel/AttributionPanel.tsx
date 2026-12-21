"use client";

/**
 * ATTR — PORT-lite attribution over a 7/30/90-day window. Brinson by sector
 * against the SPDR sector ETFs (allocation = being over/underweight the
 * sector, selection = picking names inside it; contributions in percentage
 * points of return), then realized P/L by signal source and by sleeve.
 * The sector totals sum to the active return shown in the strip — the
 * "Σ sectors" figure is printed so the two can be reconciled by eye.
 * Data: GET /intel/attribution?days=N (contract §C).
 */
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { fmtSignedUSD, fmtNum, tone } from "@/lib/format";
import { intel, REFRESH, pp, fmtPP, type Attribution } from "@/lib/intelLab";
import { Chg, Empty, Panel, Seg, Skeleton } from "@/components/term/ui";
import s from "./intel.module.css";

type Win = "7" | "30" | "90";
const WINDOWS: { value: Win; label: string }[] = [
  { value: "7", label: "7D" },
  { value: "30", label: "30D" },
  { value: "90", label: "90D" },
];

export function AttributionPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const [win, setWin] = useState<Win>("30");
  const { data, isLoading, isError, error } = useQuery<Attribution>({
    queryKey: ["intel", "attribution", win],
    queryFn: () => intel.attribution(+win),
    refetchInterval: REFRESH.attribution,
    placeholderData: (prev) => prev,
  });

  let body: ReactNode;
  if (isLoading) body = <Skeleton rows={10} />;
  else if (isError && !data)
    body = (
      <Empty>
        <span className="alert">Attribution unavailable</span> — /intel/attribution: {(error as Error)?.message ?? "no response"}
      </Empty>
    );
  else if (!data || (!data.by_sector.length && !data.by_source.length && !data.by_sleeve.length))
    body = <Empty>Nothing to attribute in the last {win} days — no holdings or closed trades in the window.</Empty>;
  else body = <AttrBody a={data} />;

  return (
    <Panel
      code="ATTR"
      title="Performance attribution"
      sub={data ? `${data.window_days}d window · Brinson vs sector ETFs` : undefined}
      actions={<Seg options={WINDOWS} value={win} onChange={setWin} label="Attribution window" />}
      className={className}
      style={style}
      flush
      scroll
      testId="panel-attribution"
    >
      {body}
    </Panel>
  );
}

function AttrBody({ a }: { a: Attribution }) {
  const t = a.totals;
  const active = t.return_pct != null && t.spy_return_pct != null ? t.return_pct - t.spy_return_pct : null;
  const sum = (k: "allocation" | "selection" | "total") => a.by_sector.reduce((x, r) => x + (r[k] ?? 0), 0);
  // The server's residual row (weight null) reconciles the table to Active.
  const trading = a.by_sector.find((r) => r.weight == null)?.total ?? null;
  const sectors = useMemo(() => [...a.by_sector].sort((x, y) => Math.abs(y.total) - Math.abs(x.total)), [a.by_sector]);
  // one scale for all three bar columns so allocation and selection compare honestly
  const max = Math.max(0.01, ...a.by_sector.flatMap((r) => [Math.abs(r.allocation), Math.abs(r.selection), Math.abs(r.total)]));

  return (
    <div>
      <div className={s.strip}>
        <Cell label="Window P/L">
          <span className={tone(t.pnl)}>{fmtSignedUSD(t.pnl, 0)}</span>
        </Cell>
        <Cell label="Book">
          <Chg value={pp(t.return_pct)} />
        </Cell>
        <Cell label="SPY">
          <Chg value={pp(t.spy_return_pct)} />
        </Cell>
        <Cell label="Active" lead title="Book return − SPY return, percentage points">
          <span className={tone(active)}>{fmtPP(active)}</span>
        </Cell>
        <Cell label="Allocation" title="Σ allocation effect across sectors">
          <span className={tone(sum("allocation"))}>{fmtPP(sum("allocation"))}</span>
        </Cell>
        <Cell label="Selection" title="Σ selection effect across sectors">
          <span className={tone(sum("selection"))}>{fmtPP(sum("selection"))}</span>
        </Cell>
        <Cell label="Trading" title="Names sold, trims, adds and timing inside the window — what today's holdings can't explain">
          <span className={tone(trading)}>{fmtPP(trading)}</span>
        </Cell>
        <Cell label="Σ rows" title="Allocation + selection + trading — equals Active" last>
          <span className={tone(sum("total"))}>{fmtPP(sum("total"))}</span>
        </Cell>
      </div>

      {sectors.length > 0 && (
        <table className={`tbl ${s.attrTbl}`}>
          <thead>
            <tr>
              <th>Sector</th>
              <th title="Average weight in the book over the window">Wt</th>
              <th title="Book's return inside the sector">Ret</th>
              <th title="Sector ETF return over the window">Bench</th>
              <th className={s.barTh} title="Effect of over/underweighting the sector vs SPY, pp">Allocation</th>
              <th className={s.barTh} title="Effect of the names picked inside the sector vs its ETF, pp">Selection</th>
              <th className={s.barTh}>Total</th>
            </tr>
          </thead>
          <tbody>
            {sectors.map((r) => (
              <tr key={r.sector}>
                <td className="txt">{r.sector}</td>
                <td>{r.weight == null ? "—" : `${fmtNum(r.weight, 1)}%`}</td>
                <td>
                  <Chg value={pp(r.return_pct)} />
                </td>
                <td>
                  <span className="dim">{r.bench_symbol ?? ""}</span> <Chg value={pp(r.bench_return_pct)} />
                </td>
                <td>
                  <DivBar v={r.allocation} max={max} />
                </td>
                <td>
                  <DivBar v={r.selection} max={max} />
                </td>
                <td>
                  <DivBar v={r.total} max={max} strong />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <div className={s.twoUp}>
        <div>
          <div className={s.subHead}>Realized by signal source</div>
          {a.by_source.length === 0 ? (
            <Empty>No closed trades in the window.</Empty>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Trades</th>
                  <th>Realized</th>
                  <th>Win</th>
                </tr>
              </thead>
              <tbody>
                {[...a.by_source]
                  .sort((x, y) => y.realized_pnl - x.realized_pnl)
                  .map((r) => (
                    <tr key={r.source}>
                      <td className="txt">{r.source}</td>
                      <td>{r.trades}</td>
                      <td className={tone(r.realized_pnl)}>{fmtSignedUSD(r.realized_pnl, 0)}</td>
                      <td>{r.win_rate == null ? "—" : `${fmtNum(r.win_rate, 0)}%`}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          )}
        </div>
        <div>
          <div className={s.subHead}>By sleeve</div>
          {a.by_sleeve.length === 0 ? (
            <Empty>No sleeve activity in the window.</Empty>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Sleeve</th>
                  <th>Trades</th>
                  <th>Realized</th>
                  <th>Unreal.</th>
                </tr>
              </thead>
              <tbody>
                {a.by_sleeve.map((r) => (
                  <tr key={r.sleeve}>
                    <td className="txt mono">{r.sleeve}</td>
                    <td>{r.trades}</td>
                    <td className={tone(r.realized_pnl)}>{fmtSignedUSD(r.realized_pnl, 0)}</td>
                    <td className={tone(r.unrealized_pnl)}>{fmtSignedUSD(r.unrealized_pnl, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}

/** Diverging bar from a centre zero line; value printed beside it, in points. */
function DivBar({ v, max, strong }: { v: number; max: number; strong?: boolean }) {
  const w = Math.min(50, (Math.abs(v) / max) * 50);
  return (
    <span className={s.div} title={fmtPP(v, 3)}>
      <span className={s.divTrack}>
        <span className={s.divZero} />
        <span className={s.divBar} style={{ left: v >= 0 ? "50%" : `${50 - w}%`, width: `${w}%`, background: v >= 0 ? "var(--up)" : "var(--down)", opacity: strong ? 0.9 : 0.6 }} />
      </span>
      <span className={`${s.divVal} ${tone(v, 0.005)}`} style={strong ? { fontWeight: 600 } : undefined}>
        {fmtPP(v)}
      </span>
    </span>
  );
}

function Cell({ label, title, lead, last, children }: { label: string; title?: string; lead?: boolean; last?: boolean; children: ReactNode }) {
  return (
    <div className={`${s.cell}${lead ? ` ${s.cellLead}` : ""}${last ? ` ${s.cellLast}` : ""}`} title={title}>
      <span className={s.cellLabel}>{label}</span>
      <span className={`num ${s.cellVal}`}>{children}</span>
    </div>
  );
}
