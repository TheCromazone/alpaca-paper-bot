"use client";

/**
 * QUEUE — "AI Instructions" (IBKR) / trade approvals (Robinhood Agents).
 * Each pending proposal is a card with a what-if block modelled on
 * thinkorswim's Analyze risk profile: the P/L ladder at the stop, the cut,
 * entry, +10% and +20%, and the post-trade position / sector / gross / cash
 * bars against their caps. Approve re-runs every cap on a fresh snapshot
 * server-side; a refusal comes back as a 400 and is shown on the card.
 */
import { useState, type CSSProperties } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agent, api, type BuyReview, type Proposal, type ReviewResult, type SellReview } from "@/lib/api";
import { fmtChg, fmtNum, fmtPx, fmtSignedUSD, fmtUSD, tone } from "@/lib/format";
import { Empty, Panel, Skeleton, marketSession, useNow } from "@/components/term/ui";
import { Tkr, dayOf, etHM } from "@/components/term/feedKit";
import { eta, invalidateAgent, pct, srcLabel, useAgentState, useFocusHold } from "./shared";
import css from "./agent.module.css";

const LIMIT_DEFAULTS = { max_gross_exposure_pct: 0.9, min_cash_reserve_pct: 0.08, max_sector_exposure_pct: 0.25 };
type Limits = typeof LIMIT_DEFAULTS;

/** Fixed hard caps from /risk/limits (neutral defaults until it loads). */
function useLimits(): Limits {
  const { data } = useQuery({ queryKey: ["risk-limits"], queryFn: api.riskLimits, staleTime: 300_000, refetchInterval: false, retry: false });
  return { ...LIMIT_DEFAULTS, ...(data ?? {}) };
}

const isBuyReview = (r: Partial<BuyReview> | Partial<SellReview> | undefined): r is BuyReview =>
  !!r && r.side === "buy" && typeof (r as BuyReview).pnl_at_stop === "number" && typeof r.est_price === "number";
const isSellReview = (r: Partial<BuyReview> | Partial<SellReview> | undefined): r is SellReview =>
  !!r && r.side === "sell" && typeof r.est_price === "number";

// ── what-if pieces ───────────────────────────────────────────────────────

/** P/L of the buy at each level, highest price first; ◆ = the binding guard (higher of stop and cut). */
export function PnlLadder({ r }: { r: BuyReview }) {
  const stopBinds = r.stop_price >= r.cut_price;
  const levels = [
    { key: "p20", label: "+20%", px: r.est_price * 1.2, pnl: r.pnl_at_plus20 },
    { key: "p10", label: "+10%", px: r.est_price * 1.1, pnl: r.pnl_at_plus10 },
    { key: "entry", label: "ENTRY", px: r.est_price, pnl: 0 },
    { key: "cut", label: `CUT −${(r.cut_pct * 100).toFixed(0)}%`, px: r.cut_price, pnl: r.pnl_at_cut, guard: !stopBinds },
    { key: "stop", label: `STOP −${(r.trail_pct * 100).toFixed(0)}%`, px: r.stop_price, pnl: r.pnl_at_stop, guard: stopBinds },
  ].sort((a, b) => b.px - a.px);
  const W = 264;
  const RH = 15;
  const H = levels.length * RH;
  const X0 = 158;
  const HALF = 40;
  const max = Math.max(1, ...levels.map((l) => Math.abs(l.pnl)));
  return (
    <svg className={css.ladder} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="P/L of this order at the stop, the cut, entry, +10% and +20%">
      <line x1={X0} x2={X0} y1={0} y2={H} stroke="var(--line-2)" />
      {levels.map((l, i) => {
        const cy = i * RH + RH / 2;
        const w = (Math.abs(l.pnl) / max) * HALF;
        const col = l.pnl > 0 ? "var(--up)" : l.pnl < 0 ? "var(--down)" : "var(--ink-3)";
        const entry = l.key === "entry";
        return (
          <g key={l.key}>
            {entry && <rect x={0} y={i * RH} width={W} height={RH} fill="var(--bg-3)" />}
            <text x={3} y={cy} dominantBaseline="central" fill={l.guard ? "var(--warn)" : entry ? "var(--ink)" : "var(--ink-3)"}>
              {l.label}
              {l.guard ? " ◆" : ""}
              {l.guard && <title>Binding guard — the higher of the trailing stop and the midday cut is hit first</title>}
            </text>
            <text x={X0 - HALF - 6} y={cy} dominantBaseline="central" textAnchor="end" fill={entry ? "var(--ink)" : "var(--ink-2)"}>
              {fmtPx(l.px)}
            </text>
            {w > 0 && <rect x={l.pnl > 0 ? X0 : X0 - w} y={cy - 3} width={w} height={6} fill={col} opacity={0.8} />}
            <text x={W - 3} y={cy} dominantBaseline="central" textAnchor="end" fill={col}>
              {entry ? "$0" : fmtSignedUSD(l.pnl)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

type CapRow = { label: string; v: number | null | undefined; cap: number; floor?: boolean; title: string };

/** Post-trade level vs its cap (or floor): neutral under, --warn near, --alert through. */
export function CapBars({ rows }: { rows: CapRow[] }) {
  return (
    <div className={css.caps}>
      {rows.map((r) => {
        const v = r.v ?? null;
        const scale = Math.max(r.floor ? r.cap * 3 : r.cap * 1.25, v ?? 0, 1e-6);
        const breach = v != null && (r.floor ? v < r.cap - 1e-9 : v > r.cap + 1e-9);
        const near = v != null && !breach && (r.floor ? v < r.cap * 1.25 : v > r.cap * 0.9);
        const col = breach ? "var(--alert)" : near ? "var(--warn)" : "var(--ink-3)";
        return (
          <div key={r.label} className={css.capRow} title={r.title}>
            <span className={css.capLbl}>{r.label}</span>
            <span className={css.capTrack}>
              <span style={{ width: `${Math.min(1, (v ?? 0) / scale) * 100}%`, background: col }} />
              <i style={{ left: `${Math.min(1, r.cap / scale) * 100}%` }} />
            </span>
            <span className={css.capVal} style={{ color: breach ? "var(--alert)" : near ? "var(--warn)" : "var(--ink)" }}>
              {pct(v)}
            </span>
            <span className={css.capCap}>
              {r.floor ? "≥" : "≤"}
              {pct(r.cap, 0)}
            </span>
          </div>
        );
      })}
    </div>
  );
}

export function BuyWhatIf({ r, limits, ladder = true }: { r: BuyReview; limits: Limits; ladder?: boolean }) {
  return (
    <div className={css.whatif}>
      {ladder && <PnlLadder r={r} />}
      <CapBars
        rows={[
          { label: "Position", v: r.post_position_pct, cap: r.max_position_pct, title: `Weight after the buy vs the dial's per-name cap (${pct(r.max_position_pct)}, ${fmtUSD(r.max_notional, { compact: true })})` },
          { label: "Sector", v: r.post_sector_exposure_pct, cap: limits.max_sector_exposure_pct, title: "Sector load after the buy vs the sector cap" },
          { label: "Gross", v: r.post_gross_exposure_pct, cap: limits.max_gross_exposure_pct, title: "Gross exposure after the buy vs the cap" },
          { label: "Cash", v: r.post_cash_reserve_pct, cap: limits.min_cash_reserve_pct, floor: true, title: "Cash after the buy vs the reserve floor" },
        ]}
      />
    </div>
  );
}

export function SellWhatIf({ r, limits }: { r: SellReview; limits: Limits }) {
  const part = r.of_qty ? r.qty / r.of_qty : null;
  return (
    <div className={css.whatif}>
      <div className={css.kvs}>
        <span>Sell</span>
        <span>
          {fmtNum(r.qty, 2)} <span className="dim">of {fmtNum(r.of_qty, 2)} sh{part != null ? ` · ${pct(part, 0)}` : ""}</span>
        </span>
        <span>Est. price</span>
        <span>{fmtPx(r.est_price)}</span>
        <span>Proceeds</span>
        <span>{fmtUSD(r.est_proceeds)}</span>
        <span>vs cost</span>
        <span className={tone(r.pnl_usd)}>
          {fmtSignedUSD(r.pnl_usd)} {r.pnl_pct != null && fmtChg(r.pnl_pct, 1)}
        </span>
      </div>
      <CapBars rows={[{ label: "Cash", v: r.post_cash_pct, cap: limits.min_cash_reserve_pct, floor: true, title: "Cash after the sale vs the reserve floor" }]} />
    </div>
  );
}

/** "$2,500" / "12.5 sh" / "all" for a proposal or review. */
function sizeOf(p: Pick<Proposal, "side" | "args">): string {
  const a = p.args ?? {};
  if (a.notional_usd != null) return fmtUSD(Number(a.notional_usd));
  return a.qty === "all" || a.qty == null ? "all shares" : `${fmtNum(Number(a.qty), 2)} sh`;
}

// ── the card ─────────────────────────────────────────────────────────────

function ProposalCard({ p, limits, paused, compact }: { p: Proposal; limits: Limits; paused: boolean; compact: boolean }) {
  const qc = useQueryClient();
  const now = useNow(15_000);
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const [more, setMore] = useState(false);
  const approve = useMutation({
    mutationFn: () => agent.approve(p.id),
    onSuccess: () => invalidateAgent(qc, true),
    // The refusal stays on the card; the pump's "error" event moves it to Decided.
    onError: () => void qc.invalidateQueries({ queryKey: ["agent-events"] }),
  });
  const decline = useMutation({
    mutationFn: () => agent.decline(p.id, reason.trim()),
    onSuccess: () => invalidateAgent(qc),
  });
  const busy = approve.isPending || decline.isPending;
  useFocusHold(declining || busy);

  const r = p.review;
  const buy = isBuyReview(r) ? r : null;
  const sell = isSellReview(r) ? r : null;
  const left = now ? eta(p.expires_at, now) : "";
  const soon = !!now && new Date(p.expires_at).getTime() - now < 15 * 60_000;
  const open = !now || marketSession(now).label === "Open";
  const thesis = p.thesis || p.args?.thesis || p.args?.reason || "";
  const err = approve.isError ? (approve.error as Error).message : decline.isError ? (decline.error as Error).message : null;
  const sideCls = p.side === "buy" ? "up" : "down";

  return (
    <article className={css.card} data-testid="proposal-card" data-busy={busy || undefined} aria-label={`Proposal ${p.id}: ${p.side} ${p.symbol}`}>
      <header className={css.cardHead}>
        <span className={`${css.side} ${sideCls}`}>{p.side.toUpperCase()}</span>
        <Tkr t={p.symbol} />
        <span className={css.size}>{sizeOf(p)}</span>
        {buy && (
          <span className={css.est}>
            ≈{fmtNum(buy.est_qty, 2)} sh @ {fmtPx(buy.est_price)}
          </span>
        )}
        <span className={css.cardMeta}>
          <span title="Who proposed it">#{p.id} · {srcLabel(p.source)}</span>
          <span style={{ color: soon ? "var(--warn)" : undefined }} title={`Expires at the ${etHM(p.expires_at)} ET close — a missed approval is no trade`}>
            {left === "" ? "" : left ? `expires ${left}` : "expired"}
          </span>
        </span>
      </header>

      {thesis && (
        <div className={css.thesisWrap}>
          <div className={css.thesis} data-open={more || undefined} data-compact={compact || undefined}>
            {thesis}
          </div>
          {thesis.length > (compact ? 90 : 160) && (
            <button type="button" className={css.link} onClick={() => setMore((m) => !m)}>
              {more ? "less" : "more"}
            </button>
          )}
        </div>
      )}

      {buy ? <BuyWhatIf r={buy} limits={limits} ladder={!compact} /> : sell ? <SellWhatIf r={sell} limits={limits} /> : <div className={css.note}>No what-if attached to this proposal.</div>}

      <div className={css.flags}>
        {buy?.is_new_name && (
          <span className="pill" title="Not held and not bought today — counts toward the dial's fresh-names/day cap">
            New name
          </span>
        )}
        {buy?.regime && <span className={`pill${buy.regime === "risk_off" ? " warn" : ""}`}>Regime {buy.regime.replace("_", " ")}</span>}
        {buy?.appetite && <span className="pill" title="Risk-appetite dial at queue time">Dial {buy.appetite}</span>}
        {!open && (
          <span className="pill warn" title="Order handlers refuse outside the regular session — approve between 09:30 and 16:00 ET">
            Mkt closed · approve in session
          </span>
        )}
        {paused && (
          <span className="pill alert" title="PAUSE blocks the agent, not you — approving still sends the order">
            Paused · approval still sends
          </span>
        )}
      </div>

      {err && (
        <div className={css.refused} role="alert" data-testid="proposal-error">
          <b>{approve.isError ? "Refused at approval" : "Decline failed"}</b> — {err}
          {approve.isError && <span className="dim"> · nothing was sent</span>}
        </div>
      )}

      {declining ? (
        <form
          className={css.actions}
          onSubmit={(e) => {
            e.preventDefault();
            decline.mutate();
          }}
        >
          <input
            className={`input ${css.reason}`}
            placeholder="reason — optional, logged with the decline"
            value={reason}
            maxLength={500}
            autoFocus
            onChange={(e) => setReason(e.target.value)}
            onKeyDown={(e) => e.key === "Escape" && setDeclining(false)}
          />
          <button type="button" className="btn" onClick={() => setDeclining(false)} disabled={busy}>
            Back
          </button>
          <button type="submit" className="btn" disabled={busy} data-testid="decline-confirm">
            {decline.isPending ? "Declining…" : "Confirm decline"}
          </button>
        </form>
      ) : (
        <div className={css.actions}>
          <button type="button" className="btn" onClick={() => setDeclining(true)} disabled={busy} data-testid="decline-btn">
            Decline
          </button>
          <span className={css.spacer} />
          <span className={css.recheck}>caps re-run at approval</span>
          <button type="button" className={`btn primary ${css.approve}`} onClick={() => approve.mutate()} disabled={busy} data-testid="approve-btn">
            {approve.isPending ? "Approving…" : `Approve ${p.side} ${p.symbol}`}
          </button>
        </div>
      )}
    </article>
  );
}

const STATUS: Record<string, { cls: string; label: string }> = {
  executed: { cls: "pill", label: "Executed" },
  declined: { cls: "pill", label: "Declined" },
  expired: { cls: "pill", label: "Expired" },
  failed: { cls: "pill alert", label: "Refused" },
  approving: { cls: "pill warn", label: "Approving" },
};

function DecidedRow({ p }: { p: Proposal }) {
  const st = STATUS[p.status] ?? { cls: "pill", label: p.status };
  const at = p.decided_at ?? p.created_at;
  const order = typeof p.result?.order_id === "string" ? (p.result.order_id as string) : null;
  const note =
    p.status === "failed" ? p.error : p.status === "declined" ? p.error || "no reason given" : p.status === "expired" ? "not approved before the close" : order ? `order ${order.slice(0, 12)}` : null;
  return (
    <div className={css.decided} data-row>
      <span className={css.time} title={`${dayOf(at)} ${etHM(at)} ET`}>
        {etHM(at)}
      </span>
      <span className={p.side === "buy" ? "up" : "down"} style={{ fontWeight: 600 }}>
        {p.side.toUpperCase()}
      </span>
      <Tkr t={p.symbol} />
      <span className={css.num}>{sizeOf(p)}</span>
      <span className={css.src}>{srcLabel(p.source)}</span>
      <span className={st.cls}>{st.label}</span>
      <span className={css.ell} style={{ color: p.status === "failed" ? "var(--alert)" : "var(--ink-3)" }} title={note ?? undefined}>
        {note}
      </span>
    </div>
  );
}

export function QueuePanel({ compact = false, className = "", style }: { compact?: boolean; className?: string; style?: CSSProperties }) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["proposals", "all"],
    queryFn: () => agent.proposals(undefined, 60),
    refetchInterval: 15_000,
    retry: false,
  });
  const { data: st } = useAgentState();
  const limits = useLimits();
  const all = data?.proposals ?? [];
  const pending = all.filter((p) => p.status === "pending");
  const decided = all.filter((p) => p.status !== "pending").slice(0, compact ? 4 : 12);
  const modes = st?.modes ?? data?.modes;
  const approveOn = modes ? (Object.entries(modes) as [string, string][]).filter(([, m]) => m === "approve").map(([r]) => r) : [];

  return (
    <Panel
      code="QUEUE"
      title="AI instructions"
      sub={
        data ? (
          <span>
            {pending.length ? <span className="pill alert">{pending.length} waiting</span> : "nothing waiting"}
            {!compact && modes && (
              <span className="dim" style={{ marginLeft: 8 }}>
                execute {modes.execute.toUpperCase()} · midday {modes.midday.toUpperCase()}
              </span>
            )}
          </span>
        ) : undefined
      }
      flush
      scroll
      className={className}
      style={style}
      testId="panel-queue"
    >
      {isLoading ? (
        <Skeleton rows={6} />
      ) : isError ? (
        <Empty>
          <span className="alert">Queue unavailable</span> — /agent/proposals did not respond. Retrying.
        </Empty>
      ) : (
        <>
          {pending.length === 0 ? (
            <div className={css.queueEmpty}>
              <b>No orders waiting for you.</b>{" "}
              {approveOn.length
                ? `${approveOn.join(" and ")} ${approveOn.length > 1 ? "are" : "is"} on APPROVE — their orders will land here.`
                : "execute and midday are on AUTO — the bot submits inside the caps. Set a window to APPROVE in CTRL to route its orders here."}{" "}
              APPROVE Loops and MCP agents queue here too.
            </div>
          ) : (
            <div className={css.cards}>
              {pending.map((p) => (
                <ProposalCard key={p.id} p={p} limits={limits} paused={!!st?.paused} compact={compact} />
              ))}
            </div>
          )}
          {decided.length > 0 && (
            <>
              <div className={css.secHead} style={{ margin: 0, padding: "0 8px" }}>
                Decided
              </div>
              {decided.map((p) => (
                <DecidedRow key={p.id} p={p} />
              ))}
            </>
          )}
        </>
      )}
    </Panel>
  );
}

/** TrendSpider-style what-if tile for the Desk's review_trade results. */
export function ReviewTile({ result }: { result: ReviewResult }) {
  const limits = useLimits();
  if (!result.ok) {
    return (
      <div className={css.tile} data-ok="false" data-testid="desk-review">
        <div className={css.tileHead}>
          <span className="panel-code">WHAT-IF</span>
          <b>{result.symbol}</b>
          <span className="pill warn">Bot would refuse</span>
        </div>
        <div className={css.tileWhy}>{result.blocked_by}</div>
      </div>
    );
  }
  return (
    <div className={css.tile} data-ok="true" data-testid="desk-review">
      <div className={css.tileHead}>
        <span className="panel-code">WHAT-IF</span>
        <span className={result.side === "buy" ? "up" : "down"} style={{ fontWeight: 600 }}>
          {result.side.toUpperCase()}
        </span>
        <b>{result.symbol}</b>
        <span className="num">{result.side === "buy" ? fmtUSD(result.notional_usd) : `${fmtNum(result.qty, 2)} sh`}</span>
        <span className="pill cyan">Within caps</span>
      </div>
      {result.side === "buy" ? <BuyWhatIf r={result} limits={limits} /> : <SellWhatIf r={result} limits={limits} />}
    </div>
  );
}
