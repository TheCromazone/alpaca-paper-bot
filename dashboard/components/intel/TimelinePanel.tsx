"use client";

/**
 * EVTS — the event timeline (Bloomberg EVTS × thinkorswim Calendar): one
 * swimlane each for held-name earnings, macro prints (FOMC / CPI / jobs),
 * the bot's routine schedule, politician / 13F filings and rule fires,
 * across −14 … +21 days with a "now" line. Positions are percentages of the
 * track, so the layout needs no measuring (renders in a hidden tab too).
 * Hover any mark for its detail in the strip below; symbols link to DES.
 * Data: GET /intel/timeline?days=21 (contract §C).
 */
import Link from "next/link";
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { intel, REFRESH, dayKey, type Timeline, type TimelineItem } from "@/lib/intelLab";
import { Empty, Panel, Skeleton, useNow } from "@/components/term/ui";
import { dayDiff, dayLabel, etHM, etKey, useHeld } from "@/components/term/feedKit";
import s from "./intel.module.css";

const PAST = 14;
const AHEAD = 21;
const N = PAST + AHEAD + 1;
const MAX_STACK = 3;
const ROW_H = 13;
const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WD = ["S", "M", "T", "W", "T", "F", "S"];
/** Lanes whose marks are many per day and carry a time: drawn as ticks at their time of day. */
const TICK_LANES = new Set(["routines"]);

const shift = (k: string, n: number) => {
  const [y, m, d] = k.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10);
};
const isDateOnly = (s: string) => /^\d{4}-\d{2}-\d{2}$/.test(s) || /T00:00:00(\.0+)?(\+00:00|Z)$/.test(s);
/** All-day marks (earnings) have no meaningful time: server flag, else a bare date. */
const allDay = (it: TimelineItem) => it.all_day ?? isDateOnly(it.at);
const dayOfItem = (it: TimelineItem) => it.date ?? dayKey(it.at);
/** Fraction of the ET day an instant falls at (0 for bare dates). */
const dayFrac = (at: string) => {
  if (isDateOnly(at)) return 0;
  const [h, m] = etHM(at).split(":").map(Number);
  return (h * 60 + m) / 1440;
};
const pct = (x: number) => `${((x / N) * 100).toFixed(3)}%`;

function color(it: TimelineItem, held: boolean) {
  if (it.severity >= 3) return "var(--alert)";
  if (it.severity >= 2) return "var(--warn)";
  if (it.lane === "routines" || it.lane === "rules") return "var(--cyan)";
  return held ? "var(--blue)" : "var(--ink-2)";
}

function Glyph({ lane, c }: { lane: string; c: string }) {
  const p = { width: 7, height: 7, viewBox: "0 0 8 8", "aria-hidden": true, className: s.tlGlyph } as const;
  if (lane === "earnings") return <svg {...p}><path d="M4 0L8 4L4 8L0 4Z" fill={c} /></svg>;
  if (lane === "macro") return <svg {...p}><rect x={0.5} y={0.5} width={7} height={7} fill={c} /></svg>;
  if (lane === "rules") return <svg {...p}><path d="M4 0.5L7.8 7.5H0.2Z" fill={c} /></svg>;
  return <svg {...p}><circle cx={4} cy={4} r={3.4} fill={c} /></svg>;
}

type Placed = { it: TimelineItem; idx: number; frac: number };

export function TimelinePanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const { data, isLoading, isError, error } = useQuery<Timeline>({
    queryKey: ["intel", "timeline", AHEAD],
    queryFn: () => intel.timeline(AHEAD),
    refetchInterval: REFRESH.timeline,
  });
  const held = useHeld();
  const now = useNow(60_000);
  const [hover, setHover] = useState<TimelineItem | null>(null);
  const today = now ? etKey(now) : null;

  const model = useMemo(() => {
    if (!data || !today) return null;
    const first = shift(today, -PAST);
    const days = Array.from({ length: N }, (_, i) => shift(first, i));
    const byLane = new Map<string, Placed[]>();
    for (const it of data.items) {
      const idx = dayDiff(first, dayOfItem(it));
      if (idx < 0 || idx >= N) continue;
      const arr = byLane.get(it.lane) ?? [];
      arr.push({ it, idx, frac: allDay(it) ? 0 : dayFrac(it.at) });
      byLane.set(it.lane, arr);
    }
    // lanes the server didn't declare still get a row
    const lanes = [...data.lanes];
    for (const id of byLane.keys()) if (!lanes.some((l) => l.id === id)) lanes.push({ id, label: id });
    return { days, lanes, byLane };
  }, [data, today]);

  const nowX = now && model ? PAST + dayFrac(new Date(now).toISOString()) : null;
  const isPast = (p: Placed) => p.idx < PAST || (p.idx === PAST && nowX != null && PAST + p.frac < nowX && !allDay(p.it));

  // default detail = the next thing that isn't a routine tick
  const upcoming = model && nowX != null ? [...model.byLane.values()].flat().filter((p) => !TICK_LANES.has(p.it.lane) && !isPast(p)) : [];
  upcoming.sort((a, b) => a.idx + a.frac - (b.idx + b.frac) || b.it.severity - a.it.severity);
  const next = upcoming[0]?.it ?? null;

  let body: ReactNode;
  if (isLoading || (data && !model)) body = <Skeleton rows={6} />;
  else if (isError && !data)
    body = (
      <Empty>
        <span className="alert">Timeline unavailable</span> — /intel/timeline: {(error as Error)?.message ?? "no response"}
      </Empty>
    );
  else if (!model || !data?.items.length) body = <Empty>No events in −{PAST}…+{AHEAD} days — no earnings, macro prints, routines, filings or rule fires.</Empty>;
  else {
    const { days, lanes, byLane } = model;
    const shown = hover ?? next;
    body = (
      <div className={s.tl} onMouseLeave={() => setHover(null)}>
        {/* day grid behind the lanes: weekends tinted, today outlined */}
        <div className={s.tlGrid} aria-hidden="true">
          {days.map((d, i) => {
            const wd = new Date(`${d}T12:00:00Z`).getUTCDay();
            return <span key={d} className={`${s.tlCol}${wd === 0 || wd === 6 ? ` ${s.tlWeekend}` : ""}${i === PAST ? ` ${s.tlToday}` : ""}`} />;
          })}
          {nowX != null && <span className={s.tlNow} style={{ left: pct(nowX) }} title="now" />}
        </div>

        <div className={s.tlAxis}>
          <span className={s.tlLabel} />
          <div className={s.tlTrack}>
            {days.map((d, i) => {
              const dd = +d.slice(8, 10);
              const wd = new Date(`${d}T12:00:00Z`).getUTCDay();
              return (
                <span key={d} className={`${s.tlTick}${i === PAST ? ` ${s.tlTickToday}` : ""}`} title={dayLabel(d)}>
                  <span className={s.tlMon}>{i === 0 || dd === 1 ? MON[+d.slice(5, 7) - 1] : ""}</span>
                  <span>{WD[wd]}</span>
                  <span className="num">{dd}</span>
                </span>
              );
            })}
          </div>
        </div>

        {lanes.map((lane) => {
          const placed = byLane.get(lane.id) ?? [];
          const tick = TICK_LANES.has(lane.id);
          const stacks = new Map<number, Placed[]>();
          if (!tick)
            for (const p of placed) {
              const a = stacks.get(p.idx) ?? [];
              a.push(p);
              stacks.set(p.idx, a);
            }
          const rows = tick || !stacks.size ? 1 : Math.min(MAX_STACK, Math.max(...[...stacks.values()].map((a) => a.length)));
          return (
            <div key={lane.id} className={s.tlLane}>
              <span className={s.tlLabel}>
                {lane.label}
                <span className="num dim">{placed.length || ""}</span>
              </span>
              <div className={s.tlTrack} style={{ height: tick ? 16 : rows * ROW_H + 6 }}>
                {tick
                  ? placed.map((p, k) => (
                      <span
                        key={k}
                        className={s.tlMark}
                        style={{ left: pct(p.idx + p.frac), background: color(p.it, false), opacity: isPast(p) ? 0.45 : 1 }}
                        title={`${p.it.title} · ${dayLabel(dayOfItem(p.it))} ${allDay(p.it) ? "" : etHM(p.it.at)}`}
                        onMouseEnter={() => setHover(p.it)}
                      />
                    ))
                  : [...stacks.entries()].map(([idx, arr]) => {
                      arr.sort((a, b) => b.it.severity - a.it.severity || a.frac - b.frac);
                      const over = arr.length > MAX_STACK ? arr.length - (MAX_STACK - 1) : 0;
                      const vis = over ? arr.slice(0, MAX_STACK - 1) : arr;
                      return (
                        <span key={idx}>
                          {vis.map((p, r) => (
                            <Item key={r} p={p} row={r} held={!!p.it.symbol && held.has(p.it.symbol)} past={isPast(p)} onHover={setHover} />
                          ))}
                          {over > 0 && (
                            <span
                              className={`${s.tlItem} num dim`}
                              style={{ left: pct(idx), width: pct(1), top: (MAX_STACK - 1) * ROW_H + 3 }}
                              title={arr.slice(MAX_STACK - 1).map((p) => p.it.symbol ?? p.it.title).join(" · ")}
                            >
                              +{over}
                            </span>
                          )}
                        </span>
                      );
                    })}
              </div>
            </div>
          );
        })}

        <div className={s.tlDetail}>{shown ? <Detail it={shown} isNext={!hover} held={!!shown.symbol && held.has(shown.symbol)} lanes={lanes} /> : <span className="dim">Hover a mark for its detail.</span>}</div>
      </div>
    );
  }

  return (
    <Panel
      code="EVTS"
      title="Event timeline"
      sub={data ? `−${PAST}d … +${AHEAD}d · ${data.items.length} events · ET` : undefined}
      className={className}
      style={style}
      flush
      testId="panel-timeline"
    >
      {body}
    </Panel>
  );
}

function Item({ p, row, held, past, onHover }: { p: Placed; row: number; held: boolean; past: boolean; onHover: (it: TimelineItem) => void }) {
  const c = color(p.it, held);
  const label = p.it.symbol ?? p.it.title;
  const st: CSSProperties = { left: pct(p.idx), width: pct(1), top: row * ROW_H + 3, opacity: past ? 0.5 : 1 };
  const inner = (
    <>
      <Glyph lane={p.it.lane} c={c} />
      <span style={{ color: p.it.symbol ? (held ? "var(--blue)" : "var(--ink)") : "var(--ink-2)" }}>{label}</span>
    </>
  );
  return p.it.symbol ? (
    <Link href={`/security/${encodeURIComponent(p.it.symbol)}`} className={s.tlItem} style={st} title={p.it.title} onMouseEnter={() => onHover(p.it)} onFocus={() => onHover(p.it)}>
      {inner}
    </Link>
  ) : (
    <span className={s.tlItem} style={st} title={p.it.title} onMouseEnter={() => onHover(p.it)}>
      {inner}
    </span>
  );
}

function Detail({ it, isNext, held, lanes }: { it: TimelineItem; isNext: boolean; held: boolean; lanes: { id: string; label: string }[] }) {
  const lane = lanes.find((l) => l.id === it.lane)?.label ?? it.lane;
  const sev = it.severity >= 3 ? "pill alert" : it.severity >= 2 ? "pill warn" : "pill";
  return (
    <>
      {isNext && <span className="pill cyan">Next</span>}
      <span className={sev}>{lane}</span>
      <span className="num">
        {dayLabel(dayOfItem(it))}
        {allDay(it) ? "" : ` ${etHM(it.at)}`}
      </span>
      {it.symbol && (
        <Link href={`/security/${encodeURIComponent(it.symbol)}`} className="tkr" style={held ? { color: "var(--blue)" } : undefined}>
          {it.symbol}
        </Link>
      )}
      <span className={s.tlDetailTitle}>{it.title}</span>
      {it.detail && <span className="dim">{it.detail}</span>}
    </>
  );
}
