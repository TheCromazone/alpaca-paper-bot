"use client";

/**
 * ACTV — the agent ledger (/agent/events): every order, proposal, approval,
 * Loop/alert fire, PAUSE and routine run, plus Public's pattern of logging
 * the decisions NOT to act ("checked, no order"), styled apart from actions.
 * A proposal row expands into asked (the thesis) vs did (what happened).
 */
import { Fragment, useMemo, useState, type CSSProperties } from "react";
import { useQuery } from "@tanstack/react-query";
import { agent, type AgentEvent, type Proposal } from "@/lib/api";
import { fmtNum, fmtPx } from "@/lib/format";
import { Empty, Panel, Seg, Skeleton } from "@/components/term/ui";
import { DayRule, ScrollArea, Tkr, dayOf, etHM, useHeld } from "@/components/term/feedKit";
import { DataAge } from "@/components/term/DataAge";
import { GROUPS, KindTag, evColor, kindMeta, pct, srcLabel, type KindGroup } from "./shared";
import css from "./agent.module.css";

type Filter = "ALL" | KindGroup;

/** A proposal event is action-needed only while it is still pending. */
function rowColor(e: AgentEvent, p: Proposal | undefined): string {
  if (e.kind === "proposal") return p && p.status !== "pending" ? "var(--ink-3)" : "var(--alert)";
  return evColor(e);
}

function Did({ p }: { p: Proposal | undefined }) {
  if (!p) return <span className="dim">proposal not in the last 60 — see BLTR</span>;
  const order = typeof p.result?.order_id === "string" ? (p.result.order_id as string) : null;
  switch (p.status) {
    case "pending":
      return <span style={{ color: "var(--alert)" }}>waiting for your approval — QUEUE</span>;
    case "approving":
      return <span style={{ color: "var(--warn)" }}>approval in flight</span>;
    case "executed":
      return (
        <span>
          approved · order <span className="num">{order ?? "—"}</span>
          {p.result?.qty != null && (
            <span className="dim">
              {" "}
              · {fmtNum(Number(p.result.qty), 2)} sh @ ~{fmtPx(Number(p.result.est_price))}
            </span>
          )}
        </span>
      );
    case "declined":
      return <span>declined{p.error ? ` — ${p.error}` : ""}</span>;
    case "expired":
      return <span className="dim">expired unapproved at the close — no trade</span>;
    case "failed":
      return <span style={{ color: "var(--alert)" }}>approved, then refused by the caps — {p.error}</span>;
    default:
      return <span>{p.status}</span>;
  }
}

function Payload({ e }: { e: AgentEvent }) {
  const p = e.payload ?? {};
  const bits: string[] = [];
  if (typeof p.order_id === "string") bits.push(`order ${p.order_id}`);
  if (p.qty != null) bits.push(`${fmtNum(Number(p.qty), 2)} sh`);
  if (p.est_price != null) bits.push(`@ ~${fmtPx(Number(p.est_price))}`);
  if (typeof p.status === "string") bits.push(p.status);
  if (p.tools != null) bits.push(`${p.tools} tool calls`);
  return bits.length ? <div className={css.detailMeta}>{bits.join(" · ")}</div> : null;
}

export function ActivityPanel({ compact = false, className = "", style }: { compact?: boolean; className?: string; style?: CSSProperties }) {
  const [filter, setFilter] = useState<Filter>("ALL");
  const [src, setSrc] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const held = useHeld();
  const { data, isLoading, isError } = useQuery({
    queryKey: ["agent-events", "feed"],
    queryFn: () => agent.agentEvents(0, 250),
    refetchInterval: 30_000,
    retry: false,
  });
  // Same cache entry as QUEUE — the "did" half of asked-vs-did.
  const { data: props } = useQuery({ queryKey: ["proposals", "all"], queryFn: () => agent.proposals(undefined, 60), refetchInterval: 15_000, retry: false });
  const byId = useMemo(() => new Map((props?.proposals ?? []).map((p) => [String(p.id), p])), [props]);

  const all = useMemo(() => data?.events ?? [], [data]);
  const groups = useMemo(() => new Set(all.map((e) => kindMeta(e.kind).group)), [all]);
  const sources = useMemo(() => [...new Set(all.map((e) => e.source))].sort(), [all]);
  const rows = all.filter((e) => (filter === "ALL" || kindMeta(e.kind).group === filter) && (!src || e.source === src));
  const checked = all.filter((e) => e.kind === "checked").length;

  return (
    <Panel
      code="ACTV"
      title="Activity"
      sub={data ? <span title={checked ? `${checked} checked, no order` : undefined}>{rows.length} events</span> : undefined}
      actions={
        <>
          {!compact && sources.length > 1 && (
            <select className={css.select} value={src} onChange={(e) => setSrc(e.target.value)} aria-label="Filter by source">
              <option value="">all sources</option>
              {sources.map((s) => (
                <option key={s} value={s}>
                  {srcLabel(s)}
                </option>
              ))}
            </select>
          )}
          <Seg<Filter>
            label="Activity kind filter"
            options={[{ value: "ALL" as Filter, label: "ALL" }, ...GROUPS.filter((g) => groups.has(g.value) || g.value === filter).map((g) => ({ value: g.value as Filter, label: g.value }))]}
            value={filter}
            onChange={(v) => {
              setFilter(v);
              setOpen(null);
            }}
          />
          {data && !compact && <DataAge at={all[0]?.at ?? null} />}
        </>
      }
      flush
      className={className}
      style={style}
      testId="panel-actv"
    >
      <div className={css.col}>
        <ScrollArea watch={`${filter}|${src}|${rows.length}|${open}`}>
          {isLoading ? (
            <Skeleton rows={10} height={14} />
          ) : isError ? (
            <Empty>
              <span className="alert">Ledger unavailable</span> — /agent/events did not respond. Retrying.
            </Empty>
          ) : rows.length === 0 ? (
            <Empty>{all.length ? "Nothing of this kind in the last 250 events." : "The ledger is empty — the next routine, order or alert lands here."}</Empty>
          ) : (
            rows.map((e, i) => {
              const day = dayOf(e.at);
              const rule = i === 0 || dayOf(rows[i - 1].at) !== day ? day : null;
              const p = e.ref ? byId.get(e.ref) : undefined;
              const isProp = ["proposal", "approved", "declined", "expired"].includes(e.kind);
              const isChecked = e.kind === "checked";
              const color = rowColor(e, isProp ? p : undefined);
              const expandable = !!e.detail || isProp || Object.keys(e.payload ?? {}).length > 0;
              const isOpen = open === e.id;
              const toggle = () => setOpen(isOpen ? null : e.id);
              return (
                <Fragment key={e.id}>
                  {rule && <DayRule dayKey={rule} />}
                  <div
                    className={`${css.evRow}${isChecked ? ` ${css.evChecked}` : ""}${isOpen ? ` ${css.evOpen}` : ""}`}
                    data-row
                    data-compact={compact || undefined}
                    style={{ boxShadow: `inset 2px 0 0 ${color}` }}
                    onClick={expandable ? toggle : undefined}
                    role={expandable ? "button" : undefined}
                    tabIndex={expandable ? 0 : undefined}
                    aria-expanded={expandable ? isOpen : undefined}
                    onKeyDown={
                      expandable
                        ? (ev) => {
                            if (ev.key === "Enter" || ev.key === " ") {
                              ev.preventDefault();
                              toggle();
                            }
                          }
                        : undefined
                    }
                  >
                    <span className={css.time} title={`${day} ${etHM(e.at)} ET`}>
                      {etHM(e.at)}
                    </span>
                    <KindTag kind={e.kind} color={isChecked ? "var(--ink-3)" : color} />
                    {!compact && <span className={css.src}>{srcLabel(e.source)}</span>}
                    <span>{e.symbol ? <Tkr t={e.symbol} held={held.has(e.symbol)} /> : null}</span>
                    <span className={css.ell} title={e.title}>
                      <span style={{ color: isChecked ? "var(--ink-2)" : "var(--ink)" }}>{e.title}</span>
                      {isChecked && <span className={css.noOrder}>no order</span>}
                      {!isOpen && e.detail && <span className={css.evDetail}>{e.detail}</span>}
                    </span>
                    <span className={css.chev} aria-hidden="true">
                      {expandable ? (isOpen ? "‹" : "›") : ""}
                    </span>
                  </div>
                  {isOpen && (
                    <div className={css.evExpand}>
                      {isProp ? (
                        <>
                          <div className={css.ad}>
                            <span className={css.adK}>Asked</span>
                            <span>{p?.thesis || e.detail || "(no thesis recorded)"}</span>
                            <span className={css.adK}>Did</span>
                            <Did p={p} />
                            {p?.review && "post_position_pct" in p.review && (
                              <>
                                <span className={css.adK}>Review</span>
                                <span className="num" style={{ textAlign: "left" }}>
                                  position {pct(p.review.post_position_pct)} · cash {pct(p.review.post_cash_reserve_pct)} · sector{" "}
                                  {pct(p.review.post_sector_exposure_pct)}
                                </span>
                              </>
                            )}
                          </div>
                        </>
                      ) : (
                        e.detail && <div className={css.evDetailFull}>{e.detail}</div>
                      )}
                      <Payload e={e} />
                      <div className={css.detailMeta}>
                        {kindMeta(e.kind).label} · {srcLabel(e.source)} · {day} {etHM(e.at)} ET · #{e.id}
                      </div>
                    </div>
                  )}
                </Fragment>
              );
            })
          )}
        </ScrollArea>
      </div>
    </Panel>
  );
}
