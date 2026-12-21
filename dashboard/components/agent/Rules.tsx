"use client";

/**
 * ALRT — standing rules: price/indicator alerts, Loops (conditional orders,
 * AUTO or APPROVE) and brief triggers, each shown as the fixed rule the user
 * signed off on (`describe`). Pause/resume, delete (confirmed), "test now"
 * (evaluates, fires nothing), and a quick-create form for a one-clause alert.
 * Loops and multi-clause rules are made by asking THE DESK.
 *
 * LOG — the fired-rule log (/rules/log).
 */
import { Fragment, useState, type CSSProperties } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agent, type Rule, type RuleMetric, type RuleTest } from "@/lib/api";
import { fmtAge, fmtNum } from "@/lib/format";
import { Empty, Panel, Skeleton, useNow } from "@/components/term/ui";
import { DayRule, ScrollArea, Tkr, dayOf, etHM } from "@/components/term/feedKit";
import { KindTag, evColor, prefillDesk, srcLabel } from "./shared";
import css from "./agent.module.css";

const RULE_CODE: Record<string, string> = { alert: "ALRT", loop: "LOOP", brief: "BRF" };
const FALLBACK_OPS = ["<", "<=", ">", ">=", "crosses_above", "crosses_below"];
const OP_TEXT: Record<string, string> = { crosses_above: "↗ crosses", crosses_below: "↘ crosses", "==": "=", "!=": "≠" };

const fmtVal = (v: unknown): string =>
  typeof v === "number" ? fmtNum(v, Number.isInteger(v) ? 0 : 2) : typeof v === "boolean" ? (v ? "yes" : "no") : String(v);

/** Observed values from a test's state: bot.rules.evaluate returns
 *  `{at, met, values, clauses:[{metric, symbol, op, value, observed, ok}]}`. */
function observed(s: unknown): string[] {
  const clauses = (s as { clauses?: unknown } | null)?.clauses;
  if (!Array.isArray(clauses)) return [];
  return clauses.map((c: Record<string, unknown>) => {
    const obs = c.observed == null ? "n/a" : fmtVal(c.observed);
    const op = OP_TEXT[String(c.op)] ?? String(c.op);
    return `${c.symbol ? `${c.symbol} ` : ""}${c.metric} ${obs} (${op} ${fmtVal(c.value)}) ${c.ok ? "✓" : "✕"}`;
  });
}

function RuleRow({
  r,
  now,
  test,
  onTest,
  testing,
  compact,
}: {
  r: Rule;
  now: number;
  test?: RuleTest | { error: string };
  onTest: () => void;
  testing: boolean;
  compact: boolean;
}) {
  const qc = useQueryClient();
  const [confirmDel, setConfirmDel] = useState(false);
  const status = useMutation({
    mutationFn: (s: "active" | "paused" | "deleted") => agent.setRuleStatus(r.id, s),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["rules"] });
      void qc.invalidateQueries({ queryKey: ["agent-events"] });
    },
  });
  const active = r.status === "active";
  const done = r.status === "done";
  const fired = r.last_fired_at ? `Last fired ${dayOf(r.last_fired_at)} ${etHM(r.last_fired_at)} ET` : "Never fired";
  const mode =
    r.kind === "loop" ? (
      <span
        className={`pill${r.mode === "auto" ? " warn" : ""}`}
        title={r.mode === "auto" ? "AUTO — the Loop submits its order inside the caps without asking" : "APPROVE — the Loop queues its order in QUEUE for your tap"}
      >
        {r.mode}
      </span>
    ) : null;
  const toggle = done ? (
    <span className="pill" title="One-shot rule that already fired">
      Done
    </span>
  ) : (
    <button
      type="button"
      className={css.mini}
      data-on={active || undefined}
      disabled={status.isPending}
      onClick={() => status.mutate(active ? "paused" : "active")}
      title={active ? "Active — click to pause" : "Paused — click to resume"}
    >
      {active ? "Active" : "Paused"}
    </button>
  );
  return (
    <>
      <div className={css.ruleRow} data-row data-status={r.status} data-compact={compact || undefined}>
        <span className={css.kind} title={r.kind === "loop" ? "Loop — places an order when the condition is met" : r.kind === "brief" ? "Brief trigger — runs a research routine" : "Alert — notifies only"}>
          {RULE_CODE[r.kind] ?? r.kind.toUpperCase()}
        </span>
        <span className={css.ruleText}>
          <span className={css.ruleName} title={r.source_text ?? undefined}>
            {r.name} {compact && mode}
          </span>
          <span className={css.ruleDesc} title={r.describe}>
            {r.describe}
          </span>
        </span>
        {!compact && <span>{mode}</span>}
        <span className={css.num} title={`Times fired · ${fired}`}>
          {r.fire_count}×
        </span>
        {!compact && (
          <span className={css.time} title={fired}>
            {r.last_fired_at && now ? fmtAge(r.last_fired_at, now) : "—"}
          </span>
        )}
        <span className={css.ruleBtns}>
          {toggle}
          {!compact && (
            <button type="button" className={css.mini} onClick={onTest} disabled={testing} title="Evaluate now — fires nothing">
              {testing ? "…" : "Test"}
            </button>
          )}
          {compact ? null : confirmDel ? (
            <>
              <button type="button" className={`${css.mini} ${css.danger}`} onClick={() => status.mutate("deleted")} disabled={status.isPending}>
                Delete?
              </button>
              <button type="button" className={css.mini} onClick={() => setConfirmDel(false)}>
                No
              </button>
            </>
          ) : (
            <button type="button" className={css.mini} onClick={() => setConfirmDel(true)} aria-label={`Delete rule ${r.name}`}>
              Del
            </button>
          )}
        </span>
      </div>
      {test && (
        <div className={css.testRow} data-cut>
          {"error" in test ? (
            <span style={{ color: "var(--alert)" }}>Test failed — {test.error}</span>
          ) : (
            <>
              <span className={`pill${test.met ? " warn" : ""}`}>{test.met ? "Met now" : "Not met"}</span>
              <span className={css.ell}>{observed(test.state).slice(0, 6).join(" · ") || "no observed values returned"}</span>
            </>
          )}
        </div>
      )}
      {status.isError && <div className={css.testRow} style={{ color: "var(--alert)" }}>{(status.error as Error).message}</div>}
    </>
  );
}

function QuickAlert({ metrics, ops }: { metrics: RuleMetric[]; ops: string[] }) {
  const qc = useQueryClient();
  const [sym, setSym] = useState("");
  const [metric, setMetric] = useState("price");
  const [op, setOp] = useState("<");
  const [value, setValue] = useState("");
  const m = metrics.find((x) => x.id === metric);
  const portfolio = m?.scope === "portfolio";
  const textual = typeof m?.example === "string";
  const create = useMutation({
    mutationFn: () => {
      const S = sym.trim().toUpperCase();
      const v: number | string = textual ? value.trim() : Number(value);
      return agent.createRule({
        kind: "alert",
        name: `${portfolio ? "" : `${S} `}${metric} ${op} ${value.trim()}`.slice(0, 80),
        condition: { all: [{ metric, ...(portfolio ? {} : { symbol: S }), op, value: v }] },
        severity: 1,
      });
    },
    onSuccess: () => {
      setValue("");
      void qc.invalidateQueries({ queryKey: ["rules"] });
    },
  });
  const valid = (portfolio || /^[A-Z][A-Z0-9.\-]{0,9}$/.test(sym.trim().toUpperCase())) && value.trim() !== "" && (textual || Number.isFinite(Number(value)));
  return (
    <form
      className={css.quick}
      onSubmit={(e) => {
        e.preventDefault();
        if (valid) create.mutate();
      }}
      data-testid="quick-alert"
    >
      <span className={css.quickLbl}>New alert</span>
      <input
        className={`input ${css.qSym}`}
        placeholder={portfolio ? "book" : "TICKER"}
        value={portfolio ? "" : sym}
        disabled={portfolio}
        onChange={(e) => setSym(e.target.value.toUpperCase())}
        aria-label="Symbol"
        maxLength={12}
        spellCheck={false}
      />
      <select className={css.select} value={metric} onChange={(e) => setMetric(e.target.value)} aria-label="Metric">
        {(["symbol", "portfolio"] as const).map((scope) => (
          <optgroup key={scope} label={scope === "symbol" ? "Symbol" : "Book / market"}>
            {metrics
              .filter((x) => x.scope === scope)
              .map((x) => (
                <option key={x.id} value={x.id}>
                  {x.label}
                </option>
              ))}
          </optgroup>
        ))}
      </select>
      <select className={css.select} value={op} onChange={(e) => setOp(e.target.value)} aria-label="Operator">
        {ops.map((o) => (
          <option key={o} value={o}>
            {OP_TEXT[o] ?? o}
          </option>
        ))}
      </select>
      <input
        className={`input ${css.qVal}`}
        placeholder={m ? `${m.example}${m.unit && m.unit !== "$" ? m.unit : ""}` : "value"}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        aria-label={`Value${m?.unit === "%" ? " in percent points (−7 = −7%)" : ""}`}
        title={m?.unit === "%" ? "Percent points: −7 means −7%" : undefined}
        inputMode={textual ? "text" : "decimal"}
      />
      <button type="submit" className="btn" disabled={!valid || create.isPending}>
        {create.isPending ? "…" : "Create"}
      </button>
      {create.isError && <span className={css.quickErr}>{(create.error as Error).message}</span>}
      <span className={css.spacer} />
      <button
        type="button"
        className={css.mini}
        onClick={() => prefillDesk("Create a Loop: when ")}
        title="Loops (orders on a condition) and multi-clause rules are compiled by THE DESK, then shown back to you in plain English to sign off"
      >
        Loops → ask the Desk
      </button>
    </form>
  );
}

const DEFAULT_METRICS: RuleMetric[] = [
  { id: "price", label: "Last price", scope: "symbol", unit: "$", example: 120 },
  { id: "day_change_pct", label: "Change today", scope: "symbol", unit: "%", example: -3 },
];

export function RulesPanel({ compact = false, className = "", style }: { compact?: boolean; className?: string; style?: CSSProperties }) {
  const now = useNow(30_000);
  const { data, isLoading, isError } = useQuery({ queryKey: ["rules", "all"], queryFn: () => agent.rules(), refetchInterval: 30_000, retry: false });
  const { data: cat } = useQuery({ queryKey: ["rules-metrics"], queryFn: agent.ruleMetrics, staleTime: 3_600_000, refetchInterval: false, retry: false });
  const [tests, setTests] = useState<Record<number, RuleTest | { error: string }>>({});
  const test = useMutation({
    mutationFn: (id: number) => agent.testRule(id),
    onSuccess: (res, id) => setTests((t) => ({ ...t, [id]: res })),
    onError: (err: Error, id) => setTests((t) => ({ ...t, [id]: { error: err.message } })),
  });
  const rules = (data?.rules ?? []).filter((r) => r.status !== "deleted");
  const live = rules.filter((r) => r.status === "active").length;
  const loops = rules.filter((r) => r.kind === "loop").length;

  return (
    <Panel
      code="ALRT"
      title="Alerts & Loops"
      sub={data ? `${live} active · ${rules.length - live} paused/done${loops ? ` · ${loops} loops` : ""}` : undefined}
      flush
      className={className}
      style={style}
      testId="panel-alrt"
    >
      <div className={css.col}>
        {!compact && <QuickAlert metrics={cat?.metrics?.length ? cat.metrics : DEFAULT_METRICS} ops={cat?.ops?.length ? cat.ops : FALLBACK_OPS} />}
        <ScrollArea watch={`${rules.length}|${Object.keys(tests).length}`}>
          {isLoading ? (
            <Skeleton rows={5} />
          ) : isError ? (
            <Empty>
              <span className="alert">Rules unavailable</span> — /rules did not respond. Retrying every 30s.
            </Empty>
          ) : rules.length === 0 ? (
            <Empty>
              No alerts or Loops yet. {compact ? "Create one in AGNT, or ask THE DESK." : "Add a price alert above, or ask THE DESK for a Loop (“buy $500 of NVDA if it closes under its 50-day”)."}
            </Empty>
          ) : (
            <>
              {!compact && (
                <div className={css.ruleHead}>
                  <span>Kind</span>
                  <span>Rule</span>
                  <span>Mode</span>
                  <span className={css.r}>Fired</span>
                  <span className={css.r}>Last</span>
                  <span />
                </div>
              )}
              {rules.map((r) => (
                <RuleRow
                  key={r.id}
                  r={r}
                  now={now}
                  compact={compact}
                  test={tests[r.id]}
                  testing={test.isPending && test.variables === r.id}
                  onTest={() => test.mutate(r.id)}
                />
              ))}
            </>
          )}
        </ScrollArea>
      </div>
    </Panel>
  );
}

export function RuleLogPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const { data, isLoading, isError } = useQuery({ queryKey: ["rules-log"], queryFn: () => agent.ruleLog(150), refetchInterval: 30_000, retry: false });
  const evs = data?.events ?? [];
  return (
    <Panel code="LOG" title="Rule fires" sub={data ? `${evs.length} recent` : undefined} flush className={className} style={style} testId="panel-log">
      <div className={css.col}>
        <ScrollArea watch={evs.length}>
          {isLoading ? (
            <Skeleton rows={8} height={14} />
          ) : isError ? (
            <Empty>
              <span className="alert">Log unavailable</span> — /rules/log did not respond.
            </Empty>
          ) : evs.length === 0 ? (
            <Empty>No alert, Loop or brief has fired yet. Checks that found nothing to do land here as CHK.</Empty>
          ) : (
            evs.map((e, i) => {
              const day = dayOf(e.at);
              const rule = i === 0 || dayOf(evs[i - 1].at) !== day ? day : null;
              const checked = e.kind === "checked";
              return (
                <Fragment key={e.id}>
                  {rule && <DayRule dayKey={rule} />}
                  <div className={`${css.logRow}${checked ? ` ${css.evChecked}` : ""}`} data-row title={e.detail ?? e.title}>
                    <span className={css.time}>{etHM(e.at)}</span>
                    <KindTag kind={e.kind} color={evColor(e)} />
                    <span className={css.src}>{srcLabel(e.source)}</span>
                    <span>{e.symbol ? <Tkr t={e.symbol} /> : null}</span>
                    <span className={css.ell}>
                      <span style={{ color: checked ? "var(--ink-2)" : "var(--ink)" }}>{e.title}</span>
                      {e.detail && <span className={css.evDetail}>{e.detail}</span>}
                    </span>
                  </div>
                </Fragment>
              );
            })
          )}
        </ScrollArea>
      </div>
    </Panel>
  );
}
