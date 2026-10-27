"use client";

/**
 * DGST — the portfolio digest (Robinhood Cortex style): one headline, the
 * day's P/L against SPY in points, what drove it, what moved most, held
 * names reporting soon, alpha since inception, and the server's bullets.
 * Data: GET /intel/digest (contract §C). Also placed on the Launchpad.
 */
import type { CSSProperties, ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { fmtSignedUSD, fmtUSD, fmtDay, tone } from "@/lib/format";
import { intel, REFRESH, pp, fmtPP, dayKey, type Digest } from "@/lib/intelLab";
import { Chg, Empty, Panel, Skeleton } from "@/components/term/ui";
import { Tkr } from "@/components/term/feedKit";
import { useCaps } from "@/components/term/useCaps";
import s from "./intel.module.css";


function session(tod: string | null) {
  const t = (tod ?? "").toLowerCase();
  if (t.includes("pre") || t.includes("bmo")) return "BMO";
  if (t.includes("aft") || t.includes("post") || t.includes("amc")) return "AMC";
  return "TNS";
}

const inDays = (d: number) => (d < 0 ? `${-d}D AGO` : d === 0 ? "TODAY" : `T+${d}D`);

export function DigestPanel({ className = "", style, compact = false }: { className?: string; style?: CSSProperties; compact?: boolean }) {
  const { data, isLoading, isError, error } = useQuery<Digest>({
    queryKey: ["intel", "digest"],
    queryFn: intel.digest,
    refetchInterval: REFRESH.digest,
  });

  let body: ReactNode;
  if (isLoading) body = <Skeleton rows={compact ? 5 : 8} />;
  else if (isError && !data)
    body = (
      <Empty>
        <span className="alert">Digest unavailable</span> — /intel/digest: {(error as Error)?.message ?? "no response"}
      </Empty>
    );
  else if (!data) body = <Empty>No digest yet — it builds from the first portfolio snapshot.</Empty>;
  else body = <DigestBody d={data} compact={compact} />;

  return (
    <Panel
      code="DGST"
      title="Portfolio digest"
      sub={data?.session ? `session ${fmtDay(data.session)}` : undefined}
      live={data ? data.as_of : undefined}
      className={className}
      style={style}
      flush
      scroll
      testId="panel-digest"
    >
      {body}
    </Panel>
  );
}

function DigestBody({ d, compact }: { d: Digest; compact: boolean }) {
  const BLACKOUT_DAYS = useCaps().blackout; // tools.py earnings buy blackout
  // compact (Launchpad) drops the bullets: the figures above already say them
  const bullets = compact ? [] : d.bullets;
  const upcoming = [...d.upcoming].sort((a, b) => a.days - b.days);
  return (
    <div className={s.digest}>
      <p className={s.headline}>{d.headline || "—"}</p>

      <div className={`${s.figs} ${compact ? s.figsCompact : ""}`}>
        {/* Named by its session: pre-market the KPI strip's "P&L today" is
            already the live move since this session's close — two different
            days, so never two things both called "day P/L". */}
        <Fig label={d.session ? `P/L ${fmtDay(d.session)}` : "Session P/L"} sub={d.equity == null ? "no snapshot" : `close equity ${fmtUSD(d.equity)}`}>
          <span className={tone(d.day_pnl)}>{fmtSignedUSD(d.day_pnl, 0)}</span> <Chg value={pp(d.day_pnl_pct)} className={s.figAside} />
        </Fig>
        <Fig label="vs SPY" sub={<>SPY <Chg value={pp(d.spy_day_pct)} /></>} lead>
          <span className={tone(d.vs_spy_pts)}>{fmtPP(d.vs_spy_pts)}</span>
        </Fig>
        <Fig label="Top driver" sub={d.top_driver ? <>day <Chg value={pp(d.top_driver.pct)} /></> : "no position moved P/L"}>
          {d.top_driver ? (
            <>
              <Tkr t={d.top_driver.symbol} /> <span className={tone(d.top_driver.pnl_usd)}>{fmtSignedUSD(d.top_driver.pnl_usd, 0)}</span>
            </>
          ) : (
            "—"
          )}
        </Fig>
        {!compact && (
          <Fig label="Top mover" sub="largest % move, held">
            {d.top_mover ? (
              <>
                <Tkr t={d.top_mover.symbol} /> <Chg value={pp(d.top_mover.day_pct)} />
              </>
            ) : (
              "—"
            )}
          </Fig>
        )}
        <Fig
          label="Inception α"
          sub={d.inception ? <>bot <Chg value={pp(d.inception.bot_pct)} /> · SPY <Chg value={pp(d.inception.spy_pct)} /></> : "needs 2+ snapshots"}
        >
          {d.inception ? <span className={tone(d.inception.alpha_pts)}>{fmtPP(d.inception.alpha_pts)}</span> : "—"}
        </Fig>
      </div>

      {bullets.length > 0 && (
        <ul className={s.bullets}>
          {bullets.map((b, i) => (
            <li key={i}>{b}</li>
          ))}
        </ul>
      )}

      <div className={s.section}>
        <span className="label">Held names reporting</span>
        {upcoming.length === 0 ? (
          <span className="dim" style={{ fontSize: 11 }}>
            none on the calendar
          </span>
        ) : (
          <div className={s.upcoming}>
            {upcoming.slice(0, compact ? 4 : 8).map((u) => {
              const blackout = u.days >= 0 && u.days <= BLACKOUT_DAYS;
              return (
                <span key={`${u.symbol}-${u.date}`} className={s.upc} title={blackout ? `Inside the ${BLACKOUT_DAYS}-day buy blackout — no top-ups` : undefined}>
                  <Tkr t={u.symbol} held />
                  <span className="num dim">{fmtDay(dayKey(u.date))}</span>
                  <span className="num dim">{session(u.time_of_day)}</span>
                  <span className={`pill${blackout ? " warn" : ""}`}>{inDays(u.days)}</span>
                </span>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function Fig({ label, sub, lead, children }: { label: string; sub?: ReactNode; lead?: boolean; children: ReactNode }) {
  return (
    <div className={`${s.fig}${lead ? ` ${s.figLead}` : ""}`}>
      <span className={s.figLabel}>{label}</span>
      <span className={`num ${s.figVal}`}>{children}</span>
      {sub && <span className={`num ${s.figSub}`}>{sub}</span>}
    </div>
  );
}
