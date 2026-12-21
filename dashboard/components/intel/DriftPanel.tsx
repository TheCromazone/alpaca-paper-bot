"use client";

/**
 * DRFT — strategy-drift review (Webull Portfolio Review): the book checked
 * against strategy.md's prompt-only rules that tools.py can't enforce —
 * stale theses, holding-period overruns, sector creep, cash below target.
 * breach = action (.pill.alert), watch = .pill.warn, ok = neutral.
 * Data: GET /intel/drift (contract §C).
 */
import type { CSSProperties, ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { intel, REFRESH, type Drift, type DriftStatus } from "@/lib/intelLab";
import { Empty, Panel, Skeleton } from "@/components/term/ui";
import { Tkr, useHeld } from "@/components/term/feedKit";
import s from "./intel.module.css";

const RANK: Record<DriftStatus, number> = { breach: 0, watch: 1, ok: 2 };
const CHIP: Record<DriftStatus, string> = { breach: "pill alert", watch: "pill warn", ok: "pill" };

export function DriftPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const { data, isLoading, isError, error } = useQuery<Drift>({
    queryKey: ["intel", "drift"],
    queryFn: intel.drift,
    refetchInterval: REFRESH.drift,
  });
  const held = useHeld();

  const checks = [...(data?.checks ?? [])].sort((a, b) => RANK[a.status] - RANK[b.status] || b.severity - a.severity);
  const n = (st: DriftStatus) => checks.filter((c) => c.status === st).length;

  let body: ReactNode;
  if (isLoading) body = <Skeleton rows={7} />;
  else if (isError && !data)
    body = (
      <Empty>
        <span className="alert">Drift review unavailable</span> — /intel/drift: {(error as Error)?.message ?? "no response"}
      </Empty>
    );
  else if (!checks.length) body = <Empty>No drift checks ran — the audit needs an open book and strategy.md.</Empty>;
  else
    body = (
      <ul className={s.drift}>
        {checks.map((c) => (
          <li key={c.id} className={`${s.driftRow}${c.status === "ok" ? ` ${s.driftOk}` : ""}`}>
            <span className={`${CHIP[c.status]} ${s.driftChip}`}>{c.status}</span>
            <div className={s.driftText}>
              <span className={s.driftTitle}>{c.title}</span>
              {c.detail && <span className={s.driftDetail}>{c.detail}</span>}
            </div>
            {c.symbols.length > 0 && (
              <span className={s.driftSyms}>
                {c.symbols.slice(0, 6).map((t) => (
                  <Tkr key={t} t={t} chip held={held.has(t)} />
                ))}
                {c.symbols.length > 6 && <span className="dim num">+{c.symbols.length - 6}</span>}
              </span>
            )}
          </li>
        ))}
      </ul>
    );

  return (
    <Panel
      code="DRFT"
      title="Strategy drift"
      sub={
        data ? (
          <span className={s.counts}>
            {n("breach") > 0 && <span className="pill alert">{n("breach")} breach</span>}
            {n("watch") > 0 && <span className="pill warn">{n("watch")} watch</span>}
            <span className="dim">{n("ok")} ok</span>
          </span>
        ) : undefined
      }
      live={data ? data.as_of : undefined}
      className={className}
      style={style}
      flush
      scroll
      testId="panel-drift"
    >
      {body}
    </Panel>
  );
}
