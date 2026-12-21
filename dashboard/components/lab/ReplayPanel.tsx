"use client";

/**
 * RPLY — routine replay (thinkorswim thinkBack for LLM runs). Pick a past
 * LLMRun, then scrub its transcript step by step: the model's text, each
 * tool call with args, ok/err, latency and (clipped) result. Beside it: the
 * book before the run, the orders it placed, and how those names moved since
 * (then → now). ←/→ step, space plays, Home/End jump.
 * Runs before the transcript column existed fall back to the compact
 * tool_trace (names, args, ok, ms — no text or results).
 * Data: GET /lab/runs, GET /lab/runs/{id}/replay (contract §D).
 */
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { fmtET, fmtNum, fmtPx, fmtUSD } from "@/lib/format";
import { lab, REFRESH, pp, type BookPosition, type LabRun, type Replay, type Step } from "@/lib/intelLab";
import { Chg, Empty, Panel, Skeleton } from "@/components/term/ui";
import { Tkr } from "@/components/term/feedKit";
import s from "./lab.module.css";

const STATUS: Record<string, string> = { ok: "pill", failed: "pill alert", budget_halt: "pill alert", running: "pill cyan", skipped: "pill" };
const PLAY_MS = 900;
const CLIP = 700;

const hms = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const fmtMs = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`);
const dur = (a: string, b: string | null) => {
  if (!b) return "—";
  const sec = Math.max(0, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000));
  return sec >= 60 ? `${Math.floor(sec / 60)}m ${String(sec % 60).padStart(2, "0")}s` : `${sec}s`;
};
const str = (v: unknown) => (v == null ? "" : typeof v === "string" ? v : JSON.stringify(v));

export function ReplayPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const runs = useQuery({ queryKey: ["lab", "runs"], queryFn: () => lab.runs(80), refetchInterval: REFRESH.runs });
  const [routine, setRoutine] = useState("all");
  const [picked, setPicked] = useState<number | null>(null);

  const all = runs.data?.runs ?? [];
  const list = all.filter((r) => routine === "all" || r.routine === routine);
  const routines = [...new Set(all.map((r) => r.routine))];
  const id = picked ?? (list.find((r) => r.has_transcript) ?? list[0])?.id ?? null;
  const run = all.find((r) => r.id === id) ?? null;

  let picker: ReactNode;
  if (runs.isLoading) picker = <Skeleton rows={10} height={26} />;
  else if (runs.isError && !runs.data)
    picker = (
      <Empty>
        <span className="alert">Runs unavailable</span> — /lab/runs: {runs.error.message}
      </Empty>
    );
  else if (!list.length) picker = <Empty>No LLM runs recorded{routine === "all" ? "" : ` for ${routine}`} yet.</Empty>;
  else
    picker = list.map((r) => (
      <button key={r.id} type="button" className={`${s.run}${r.id === id ? ` ${s.runOn}` : ""}`} onClick={() => setPicked(r.id)} aria-pressed={r.id === id}>
        <span className={s.runTop}>
          <span className={s.runName}>{r.routine}</span>
          <span className={STATUS[r.status] ?? "pill"}>{r.status.replace("_", " ")}</span>
        </span>
        <span className={s.runSub}>
          <span className="num">{fmtET(r.started_at)}</span>
          <span className="num">{r.tool_calls} tools</span>
          {!r.has_transcript && <span className={s.noTx}>no transcript</span>}
        </span>
      </button>
    ));

  return (
    <Panel
      code="RPLY"
      title="Routine replay"
      sub={run ? `${run.routine} · ${fmtET(run.started_at)} ET · run #${run.id}` : "thinkBack for the bot's LLM routines"}
      className={className}
      style={style}
      flush
      testId="panel-replay"
    >
      <div className={s.rply}>
        <aside className={s.picker}>
          <div className={s.pickHead}>
            <select className={`input ${s.sel}`} value={routine} onChange={(e) => {
                setRoutine(e.target.value);
                setPicked(null);
              }} aria-label="Routine filter">
              <option value="all">All routines</option>
              {routines.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
            <span className="num dim">{list.length}</span>
          </div>
          <div className={s.runList}>{picker}</div>
        </aside>
        {id == null ? <Empty>Pick a run to replay.</Empty> : <ReplayView key={id} id={id} run={run} />}
      </div>
    </Panel>
  );
}

function ReplayView({ id, run }: { id: number; run: LabRun | null }) {
  const q = useQuery({ queryKey: ["lab", "replay", id], queryFn: () => lab.replay(id), staleTime: 60_000 });
  const [cur, setCur] = useState(0);
  const [playing, setPlaying] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const cards = useRef<(HTMLDivElement | null)[]>([]);

  const steps = q.data?.steps ?? [];
  const last = Math.max(0, steps.length - 1);
  const live = playing && cur < last;

  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => setCur((c) => Math.min(c + 1, last)), PLAY_MS);
    return () => clearInterval(t);
  }, [live, last]);

  // keep the current card in view inside the step list (never scrolls the page)
  useEffect(() => {
    const box = listRef.current;
    const el = cards.current[cur];
    if (!box || !el) return;
    if (el.offsetTop < box.scrollTop || el.offsetTop + el.offsetHeight > box.scrollTop + box.clientHeight) box.scrollTop = Math.max(0, el.offsetTop - 6);
  }, [cur]);

  const go = (i: number) => setCur(Math.max(0, Math.min(last, i)));
  const jump = (i: number) => {
    setPlaying(false);
    go(i);
  };
  const toggle = () => {
    if (live) return setPlaying(false);
    if (cur >= last) setCur(0);
    setPlaying(true);
  };
  const onKey = (e: KeyboardEvent) => {
    const k = e.key;
    const el = e.target as HTMLElement;
    if (el.closest("input, select, textarea, summary") || (k === " " && el.closest("button, a"))) return;
    if (k === "ArrowRight") jump(cur + 1);
    else if (k === "ArrowLeft") jump(cur - 1);
    else if (k === "Home") jump(0);
    else if (k === "End") jump(last);
    else if (k === " ") toggle();
    else return;
    e.preventDefault();
  };

  if (q.isLoading) return <div className={s.view}><Skeleton rows={10} height={22} /></div>;
  if (q.isError || !q.data)
    return (
      <div className={s.view}>
        <Empty>
          <span className="alert">Replay unavailable</span> — /lab/runs/{id}/replay: {q.error?.message ?? "no data"}
        </Empty>
      </div>
    );

  const d = q.data;
  const r = { ...run, ...d.run };
  const st = steps[cur];
  const fromTrace = !(d.run.has_transcript ?? run?.has_transcript);

  return (
    <div className={s.view}>
      <div className={s.main} tabIndex={0} onKeyDown={onKey} aria-label="Replay — arrow keys step, space plays">
        <div className={s.ctrl}>
          <button type="button" className={s.cbtn} onClick={() => jump(0)} disabled={!steps.length} title="First step (Home)">
            |◀
          </button>
          <button type="button" className={s.cbtn} onClick={() => jump(cur - 1)} disabled={!steps.length} title="Previous step (←)">
            ◀
          </button>
          <button type="button" className={`${s.cbtn} ${s.play}`} onClick={toggle} disabled={steps.length < 2} title="Play / pause (space)">
            {live ? "❚❚" : "▶"}
          </button>
          <button type="button" className={s.cbtn} onClick={() => jump(cur + 1)} disabled={!steps.length} title="Next step (→)">
            ▶
          </button>
          <button type="button" className={s.cbtn} onClick={() => jump(last)} disabled={!steps.length} title="Last step (End)">
            ▶|
          </button>
          <span className={`num ${s.pos}`}>
            STEP {steps.length ? String(cur + 1).padStart(2, "0") : "00"}/{String(steps.length).padStart(2, "0")}
            {st?.turn != null && <span className="dim"> · T{st.turn}</span>}
            {st?.at && <span className="dim"> · {hms(st.at)}</span>}
          </span>
          <div className={s.scrub}>
            <div className={s.ticks} aria-hidden="true">
              {steps.map((x, i) => (
                <span
                  key={i}
                  className={`${s.tick}${i === cur ? ` ${s.tickOn}` : ""}`}
                  style={{ background: x.kind === "text" ? "var(--cyan)" : x.ok === false ? "var(--alert)" : "var(--ink-3)", opacity: i <= cur ? 1 : 0.3 }}
                />
              ))}
            </div>
            <input className={s.range} type="range" min={0} max={last} value={cur} onChange={(e) => jump(+e.target.value)} aria-label="Scrub steps" disabled={steps.length < 2} />
          </div>
        </div>
        {fromTrace && <div className={s.traceNote}>No transcript for this run — showing the compact tool trace (names, args, ok, latency). Text and results were not recorded before the replay build.</div>}
        <div className={s.steps} ref={listRef}>
          {!steps.length ? (
            <Empty>This run recorded no steps{r.error ? ` — it ended with: ${r.error}` : "."}</Empty>
          ) : (
            steps.map((x, i) => (
              <div
                key={i}
                ref={(el) => {
                  cards.current[i] = el;
                }}
                className={`${s.step}${i === cur ? ` ${s.stepOn}` : ""}${i > cur ? ` ${s.stepAhead}` : ""}`}
                onClick={() => jump(i)}
              >
                <StepCard st={x} i={i} />
              </div>
            ))
          )}
        </div>
      </div>

      <aside className={s.side}>
        <section className={s.box}>
          <div className={s.boxHead}>Run</div>
          <div className={s.kv}>
            <span>Routine</span>
            <b className="mono">{r.routine}</b>
            <span>Status</span>
            <span>
              <span className={STATUS[r.status ?? ""] ?? "pill"}>{(r.status ?? "—").replace("_", " ")}</span>
            </span>
            <span>Started</span>
            <span className="num">{r.started_at ? `${fmtET(r.started_at)} ET` : "—"}</span>
            <span>Duration</span>
            <span className="num">{r.started_at ? dur(r.started_at, r.finished_at ?? null) : "—"}</span>
            <span>Steps · tools</span>
            <span className="num">
              {steps.length} · {r.tool_calls ?? steps.filter((x) => x.kind === "tool").length}
            </span>
            {d.run.model && (
              <>
                <span>Model</span>
                <span className="mono">{d.run.model}</span>
              </>
            )}
          </div>
          {d.run.error && <div className={s.err}>{d.run.error}</div>}
          {d.run.summary && <div className={s.summary}>{d.run.summary}</div>}
        </section>
        <Book b={d.book_before} />
        <Trades d={d} />
        <Outcomes d={d} />
      </aside>
    </div>
  );
}

function StepCard({ st, i }: { st: Step; i: number }) {
  const args = str(st.args);
  const out = st.error ?? st.result ?? null;
  return (
    <>
      <div className={s.stepHead}>
        <span className="num dim">#{String(i + 1).padStart(2, "0")}</span>
        {st.turn != null && <span className="num dim">T{st.turn}</span>}
        {st.kind === "text" ? <span className="pill cyan">Model</span> : <span className={s.toolName}>{st.name ?? "tool"}</span>}
        {st.kind === "tool" && st.ok != null && <span className={st.ok ? "pill" : "pill alert"}>{st.ok ? "ok" : "err"}</span>}
        {st.ms != null && <span className="num dim">{fmtMs(st.ms)}</span>}
        <span className="num dim" style={{ marginLeft: "auto" }}>
          {st.at ? hms(st.at) : ""}
        </span>
      </div>
      {st.kind === "text" ? (
        <div className={s.text}>{st.text || <span className="dim">(empty)</span>}</div>
      ) : (
        <>
          {args && (
            <pre className={s.mono} title={args.length > 240 ? args : undefined}>
              <span className="dim">args </span>
              {args.length > 240 ? `${args.slice(0, 240)}…` : args}
            </pre>
          )}
          {out != null &&
            (out.length > CLIP ? (
              <details className={s.more} onClick={(e) => e.stopPropagation()}>
                <summary>
                  <pre className={`${s.mono}${st.error ? ` ${s.monoErr}` : ""}`}>{out.slice(0, CLIP)}…</pre>
                  <span className={`${s.moreLink} ${s.moreOpen}`}>show all {out.length.toLocaleString()} chars</span>
                  <span className={`${s.moreLink} ${s.moreClose}`}>collapse</span>
                </summary>
                <pre className={`${s.mono}${st.error ? ` ${s.monoErr}` : ""}`}>{out}</pre>
              </details>
            ) : (
              <pre className={`${s.mono}${st.error ? ` ${s.monoErr}` : ""}`}>{out}</pre>
            ))}
        </>
      )}
    </>
  );
}

function Book({ b }: { b: Replay["book_before"] }) {
  const pos: BookPosition[] = Array.isArray(b?.positions) ? b.positions : [];
  const val = (p: BookPosition) => p.market_value ?? p.value ?? null;
  const cashPct = b?.cash != null && b?.equity ? b.cash / b.equity : null;
  return (
    <section className={s.box}>
      <div className={s.boxHead}>Book before</div>
      {!b ? (
        <Empty>No snapshot before this run.</Empty>
      ) : (
        <>
          <div className={s.kv}>
            <span>Equity</span>
            <span className="num">{b.equity == null ? "—" : fmtUSD(b.equity)}</span>
            <span>Cash</span>
            <span className="num">
              {b.cash == null ? "—" : fmtUSD(b.cash)}
              {cashPct != null && <span className="dim"> · {fmtNum(cashPct * 100, 1)}%</span>}
            </span>
            <span>Positions</span>
            <span className="num">{Array.isArray(b.positions) ? pos.length : b.positions ? Object.keys(b.positions).length : 0}</span>
          </div>
          {pos.length > 0 && (
            <div className={s.chips}>
              {[...pos]
                .sort((x, y) => (val(y) ?? 0) - (val(x) ?? 0))
                .slice(0, 16)
                .map((p) => {
                  const t = p.symbol ?? p.ticker ?? "?";
                  return (
                    <span key={t} className={s.posChip} title={val(p) != null ? fmtUSD(val(p) as number) : undefined}>
                      <Tkr t={t} />
                      {val(p) != null && b.equity ? <span className="num dim">{fmtNum(((val(p) as number) / b.equity) * 100, 1)}%</span> : null}
                    </span>
                  );
                })}
            </div>
          )}
        </>
      )}
    </section>
  );
}

function Trades({ d }: { d: Replay }) {
  return (
    <section className={s.box}>
      <div className={s.boxHead}>Orders this run · {d.trades.length}</div>
      {!d.trades.length ? (
        <Empty>No orders — research / log-only run, or nothing passed the caps.</Empty>
      ) : (
        <table className="tbl">
          <thead>
            <tr>
              <th>Side</th>
              <th style={{ textAlign: "left" }}>Sym</th>
              <th>Qty</th>
              <th>Notional</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {d.trades.map((t, i) => (
              <tr key={t.id ?? i}>
                <td className={`txt ${t.side === "buy" ? "up" : "down"}`} style={{ fontWeight: 600 }}>
                  {t.side.toUpperCase()}
                </td>
                <td className="txt">
                  <Tkr t={t.symbol ?? t.ticker ?? "?"} />
                </td>
                <td>{t.qty == null ? "—" : fmtNum(t.qty, t.qty % 1 ? 3 : 0)}</td>
                <td>{t.notional == null ? "—" : fmtUSD(t.notional)}</td>
                <td className="txt dim">{t.status ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!!d.proposals?.length && (
        <div className={s.chips} style={{ paddingTop: 6 }}>
          <span className="label">Queued for approval</span>
          {d.proposals.map((p) => (
            <span key={p.id} className={s.posChip}>
              <span className={p.side === "buy" ? "up" : "down"}>{p.side.toUpperCase()}</span>
              <Tkr t={p.symbol} />
              <span className={p.status === "pending" ? "pill warn" : "pill"}>{p.status}</span>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}

function Outcomes({ d }: { d: Replay }) {
  return (
    <section className={s.box}>
      <div className={s.boxHead}>Outcome since</div>
      {!d.outcomes.length ? (
        <Empty>No traded names to follow up.</Empty>
      ) : (
        <table className="tbl">
          <thead>
            <tr>
              <th style={{ textAlign: "left" }}>Sym</th>
              <th>Then</th>
              <th>Now</th>
              <th>Chg</th>
              <th>Days</th>
            </tr>
          </thead>
          <tbody>
            {d.outcomes.map((o, i) => (
              <tr key={`${o.symbol}-${i}`} title={`${o.side} ${o.symbol}`}>
                <td className="txt">
                  <span className={o.side === "buy" ? "up" : "down"} style={{ fontSize: 9, marginRight: 4 }}>
                    {o.side === "buy" ? "▲" : "▼"}
                  </span>
                  <Tkr t={o.symbol} />
                </td>
                <td>{fmtPx(o.price_then)}</td>
                <td>{fmtPx(o.price_now)}</td>
                <td>
                  <Chg value={pp(o.change_pct)} />
                </td>
                <td className="dim">{o.days ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {d.outcomes.length > 0 && <OutcomeNote d={d} />}
    </section>
  );
}

/** One line that says whether the run's calls aged well: buys that rose, sells that fell. */
function OutcomeNote({ d }: { d: Replay }) {
  const scored = d.outcomes.filter((o) => o.change_pct != null);
  if (!scored.length) return null;
  const right = scored.filter((o) => (o.side === "buy" ? (o.change_pct as number) > 0 : (o.change_pct as number) < 0)).length;
  return (
    <div className={s.note}>
      {right}/{scored.length} calls aged right <span className="dim">· buys that rose, sells that fell since</span>
    </div>
  );
}
