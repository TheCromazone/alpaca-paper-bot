"use client";

/**
 * SLV — virtual sleeves: every trade is tagged with the actor that placed it
 * (LLM routines, Loops, the Desk, the manual ticket, synthetic stops, MCP
 * proposals, the retired quant tick) and FIFO lots realize P/L back to the
 * sleeve that bought them, so each strategy gets its own sub-account curve
 * inside the one paper account. Totals row reconciles the sleeves.
 * Data: GET /lab/sleeves (contract §D).
 */
import type { CSSProperties, ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { fmtDay, fmtSignedUSD, tone } from "@/lib/format";
import { lab, REFRESH, type Sleeve } from "@/lib/intelLab";
import { Empty, Panel, Skeleton, Spark } from "@/components/term/ui";
import s from "./lab.module.css";

const NAMES: Record<string, string> = {
  llm: "LLM routines",
  core: "SPY core",
  loop: "Loops",
  desk: "Desk chat",
  user: "Manual ticket",
  synthetic: "Synthetic stops",
  mcp: "MCP proposals",
  quant: "Quant tick (retired)",
};
const ORDER = Object.keys(NAMES);

export function SleevesPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const { data, isLoading, isError, error } = useQuery({ queryKey: ["lab", "sleeves"], queryFn: lab.sleeves, refetchInterval: REFRESH.sleeves });

  const by = new Map((data?.sleeves ?? []).map((x) => [x.sleeve, x]));
  const ids = [...ORDER, ...[...by.keys()].filter((k) => !NAMES[k])];
  const rows = ids.map((id) => by.get(id) ?? null);
  const live = (data?.sleeves ?? []).filter((x) => x.trades > 0 || x.open_lots > 0);
  const sum = (k: "trades" | "buys" | "sells" | "realized_pnl" | "unrealized_pnl" | "open_lots") => (data?.sleeves ?? []).reduce((a, x) => a + (x[k] ?? 0), 0);

  let body: ReactNode;
  if (isLoading) body = <Skeleton rows={9} />;
  else if (isError && !data)
    body = (
      <Empty>
        <span className="alert">Sleeves unavailable</span> — /lab/sleeves: {(error as Error)?.message ?? "no response"}
      </Empty>
    );
  else if (!live.length) body = <Empty>No sleeve-tagged trades yet. Every order from here on is tagged with the actor that placed it.</Empty>;
  else
    body = (
      <>
        <table className="tbl">
          <thead>
            <tr>
              <th>Sleeve</th>
              <th title="Buys / sells">Trades</th>
              <th>Realized</th>
              <th>Unreal.</th>
              <th>Total</th>
              <th title="Open FIFO lots">Lots</th>
              <th>Curve</th>
            </tr>
          </thead>
          <tbody>
            {ids.map((id, i) => {
              const x = rows[i];
              const tot = x ? x.realized_pnl + x.unrealized_pnl : null;
              return (
                <tr key={id} className={x && (x.trades || x.open_lots) ? undefined : s.idle}>
                  <td className="txt" title={id}>
                    {NAMES[id] ?? id}
                  </td>
                  <td>
                    {x ? (
                      <>
                        {x.trades}
                        <span className="dim">
                          {" "}
                          {x.buys}/{x.sells}
                        </span>
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className={tone(x?.realized_pnl)}>{x ? fmtSignedUSD(x.realized_pnl, 0) : "—"}</td>
                  <td className={tone(x?.unrealized_pnl)}>{x ? fmtSignedUSD(x.unrealized_pnl, 0) : "—"}</td>
                  <td className={tone(tot)} style={{ fontWeight: 600 }}>
                    {tot == null ? "—" : fmtSignedUSD(tot, 0)}
                  </td>
                  <td>{x ? x.open_lots : "—"}</td>
                  <td>{x && x.curve.length > 1 ? <span className={s.sparkCell}><Spark data={x.curve.map((p) => p.value)} width={72} height={16} /></span> : <span className="dim">—</span>}</td>
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr className={s.totals}>
              <td className="txt">All sleeves</td>
              <td>
                {sum("trades")}
                <span className="dim">
                  {" "}
                  {sum("buys")}/{sum("sells")}
                </span>
              </td>
              <td className={tone(sum("realized_pnl"))}>{fmtSignedUSD(sum("realized_pnl"), 0)}</td>
              <td className={tone(sum("unrealized_pnl"))}>{fmtSignedUSD(sum("unrealized_pnl"), 0)}</td>
              <td className={tone(sum("realized_pnl") + sum("unrealized_pnl"))} style={{ fontWeight: 600 }}>
                {fmtSignedUSD(sum("realized_pnl") + sum("unrealized_pnl"), 0)}
              </td>
              <td>{sum("open_lots")}</td>
              <td />
            </tr>
          </tfoot>
        </table>
        <div className={s.multiples}>
          {live
            .filter((x) => x.curve.length > 1)
            .map((x) => (
              <Multiple key={x.sleeve} x={x} />
            ))}
        </div>
      </>
    );

  return (
    <Panel
      code="SLV"
      title="Virtual sleeves"
      sub={data ? `${live.length} active · FIFO lots realize to the buying sleeve` : undefined}
      className={className}
      style={style}
      flush
      scroll
      testId="panel-sleeves"
    >
      {body}
    </Panel>
  );
}

/** One sleeve's curve; zero line drawn when the curve crosses it (P/L curves). */
function Multiple({ x }: { x: Sleeve }) {
  const v = x.curve.map((p) => p.value);
  const lo = Math.min(...v);
  const hi = Math.max(...v);
  const lastV = v[v.length - 1];
  const chg = lastV - v[0];
  return (
    <div className={s.mult}>
      <div className={s.multHead}>
        <span>{NAMES[x.sleeve] ?? x.sleeve}</span>
        <span className={`num ${tone(chg)}`}>{fmtSignedUSD(chg, 0)}</span>
      </div>
      <Spark data={v} width={168} height={38} baseline={lo <= 0 && hi >= 0 ? 0 : undefined} />
      <div className={`num ${s.multFoot}`}>
        <span>{fmtDay(x.curve[0].date.slice(0, 10))}</span>
        <span>
          lo {fmtSignedUSD(lo, 0)} · hi {fmtSignedUSD(hi, 0)}
        </span>
        <span>{fmtDay(x.curve[x.curve.length - 1].date.slice(0, 10))}</span>
      </div>
    </div>
  );
}
