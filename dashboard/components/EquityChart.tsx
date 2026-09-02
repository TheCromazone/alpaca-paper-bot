"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, HistoryPoint } from "@/lib/api";
import { fmtUSDShort } from "@/lib/format";

/**
 * Terminal-grade equity chart: portfolio vs S&P 500.
 *
 * - "%" mode (default) rebases both series to 0% at the window start — the
 *   honest apples-to-apples comparison. "$" mode shows raw equity with SPY
 *   indexed to the same starting dollars.
 * - Range tabs re-query /portfolio/history (1W/1M/3M/ALL).
 * - Stats strip is computed for the SELECTED window (the scorecard next to
 *   the chart stays since-inception).
 * - Underwater band below the main pane plots drawdown from running peak.
 * - 15-min snapshots are min-max decimated to ~500 render points so the SVG
 *   stays light; stats always run on the full series.
 */

type Pt = { t: number; eq: number; spy: number };

const RANGES = [
  { key: "1W", days: 7 },
  { key: "1M", days: 30 },
  { key: "3M", days: 90 },
  { key: "ALL", days: 365 },
] as const;
type RangeKey = (typeof RANGES)[number]["key"];

export function EquityChart() {
  const [range, setRange] = useState<RangeKey>("1M");
  const [mode, setMode] = useState<"pct" | "usd">("pct");
  const days = RANGES.find((r) => r.key === range)!.days;

  const { data: history } = useQuery<HistoryPoint[]>({
    queryKey: ["history", days],
    queryFn: () => api.history(days),
    refetchInterval: 30_000,
  });

  const ref = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 430 });
  const [hoverT, setHoverT] = useState<number | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver((entries) => {
      for (const e of entries) {
        const r = e.contentRect;
        if (r.width > 0 && r.height > 0) setSize({ w: r.width, h: r.height });
      }
    });
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);

  // ── Full-series derived data (stats + drawdown) ──
  const full = useMemo<Pt[]>(
    () =>
      (history ?? [])
        .filter((p) => p.spy_close != null)
        .map((p) => ({
          t: new Date(p.at).getTime(),
          eq: p.equity,
          spy: p.spy_close as number,
        })),
    [history],
  );

  const derived = useMemo(() => {
    if (full.length < 2) return null;
    const first = full[0];
    const last = full[full.length - 1];

    // Drawdown series from running peak (full resolution).
    let peak = -Infinity;
    let maxDD = 0;
    const dd: { t: number; v: number }[] = new Array(full.length);
    for (let i = 0; i < full.length; i++) {
      const p = full[i];
      if (p.eq > peak) peak = p.eq;
      const v = p.eq / peak - 1;
      dd[i] = { t: p.t, v };
      if (v < maxDD) maxDD = v;
    }

    // Daily closes → returns → vol + best/worst day.
    const dayClose = new Map<string, Pt>();
    for (const p of full) dayClose.set(new Date(p.t).toISOString().slice(0, 10), p);
    const closes = [...dayClose.values()];
    const dailyRet: { t: number; r: number }[] = [];
    for (let i = 1; i < closes.length; i++) {
      const r = closes[i].eq / closes[i - 1].eq - 1;
      if (r !== 0) dailyRet.push({ t: closes[i].t, r });
    }
    let vol: number | null = null;
    let best: { t: number; r: number } | null = null;
    let worst: { t: number; r: number } | null = null;
    if (dailyRet.length >= 2) {
      const mean = dailyRet.reduce((s, d) => s + d.r, 0) / dailyRet.length;
      const varr =
        dailyRet.reduce((s, d) => s + (d.r - mean) ** 2, 0) / (dailyRet.length - 1);
      vol = Math.sqrt(varr) * Math.sqrt(252);
      best = dailyRet.reduce((a, b) => (b.r > a.r ? b : a));
      worst = dailyRet.reduce((a, b) => (b.r < a.r ? b : a));
    }

    // Window high / low on equity.
    let hi = full[0];
    let lo = full[0];
    for (const p of full) {
      if (p.eq > hi.eq) hi = p;
      if (p.eq < lo.eq) lo = p;
    }

    const portRet = last.eq / first.eq - 1;
    const spyRet = last.spy / first.spy - 1;
    return { first, last, dd, maxDD, vol, best, worst, hi, lo, portRet, spyRet };
  }, [full]);

  // ── Decimated render series ──
  const pts = useMemo(() => decimate(full, (p) => p.eq), [full]);
  const ddPts = useMemo(
    () => (derived ? decimate(derived.dd, (p) => p.v) : []),
    [derived],
  );

  if (!derived || pts.length < 2) {
    return (
      <div
        ref={ref}
        style={{
          position: "relative",
          width: "100%",
          height: 560,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <span className="mono smallcaps" style={{ fontSize: 10, color: "var(--ink-faint)" }}>
          gathering equity history…
        </span>
      </div>
    );
  }

  const { first, last } = derived;
  const toVal = (p: Pt) => (mode === "pct" ? p.eq / first.eq - 1 : p.eq);
  const toSpy = (p: Pt) =>
    mode === "pct" ? p.spy / first.spy - 1 : (p.spy / first.spy) * first.eq;
  const fmtVal = (v: number) =>
    mode === "pct" ? `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(1)}%` : fmtUSDShort(v);

  // ── Layout ──
  const { w } = size;
  const controlsH = 62; // controls + stats rows (HTML, above the svg)
  const svgH = 560 - controlsH;
  const padL = 10;
  const padR = 78;
  const padT = 12;
  const xAxisH = 22;
  const ddH = 54;
  const ddGap = 16;
  const mainB = svgH - xAxisH - ddH - ddGap; // bottom y of main pane
  const ddTop = svgH - xAxisH - ddH;

  const xMin = first.t;
  const xMax = last.t;
  const xScale = (t: number) =>
    padL + ((t - xMin) / (xMax - xMin || 1)) * (w - padL - padR);

  const vals = pts.flatMap((p) => [toVal(p), toSpy(p)]);
  let yMin = Math.min(...vals);
  let yMax = Math.max(...vals);
  const yPad = (yMax - yMin) * 0.08 || 1;
  yMin -= yPad;
  yMax += yPad;
  const yScale = (v: number) =>
    padT + (1 - (v - yMin) / (yMax - yMin || 1)) * (mainB - padT);

  const ddMin = Math.min(derived.maxDD, -0.001);
  const ddScale = (v: number) => ddTop + (v / ddMin) * ddH;

  const eqPath = linePath(pts, (p) => xScale(p.t), (p) => yScale(toVal(p)));
  const spyPath = linePath(pts, (p) => xScale(p.t), (p) => yScale(toSpy(p)));
  const eqArea =
    eqPath +
    ` L${xScale(last.t).toFixed(2)},${mainB} L${xScale(first.t).toFixed(2)},${mainB} Z`;
  const ddPath = linePath(ddPts, (p) => xScale(p.t), (p) => ddScale(p.v));
  const ddArea =
    ddPath +
    ` L${xScale(ddPts[ddPts.length - 1].t).toFixed(2)},${ddTop} L${xScale(ddPts[0].t).toFixed(2)},${ddTop} Z`;

  const yTicks = niceTicks(yMin, yMax, 5);
  const xTicks = Array.from({ length: 6 }, (_, i) => xMin + ((xMax - xMin) * i) / 5);
  const fmtTick = (t: number) =>
    new Date(t).toLocaleDateString("en-US", range === "1W"
      ? { weekday: "short", day: "numeric" }
      : { month: "short", day: "numeric" });

  const lastVal = toVal(last);
  const lastSpy = toSpy(last);
  const up = last.eq >= first.eq;

  // Right-edge badges — nudge apart if overlapping.
  let badgeEqY = yScale(lastVal);
  let badgeSpyY = yScale(lastSpy);
  if (Math.abs(badgeEqY - badgeSpyY) < 18) {
    const mid = (badgeEqY + badgeSpyY) / 2;
    badgeEqY = mid + (badgeEqY <= badgeSpyY ? -9 : 9);
    badgeSpyY = mid + (badgeEqY <= badgeSpyY ? 9 : -9);
  }

  // Hover snap (binary-ish search on decimated series).
  const hover = hoverT != null ? nearest(pts, hoverT) : null;
  const hoverDD = hoverT != null && ddPts.length ? nearest(ddPts, hoverT) : null;

  function onMove(e: React.MouseEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    setHoverT(xMin + ((mx - padL) / (w - padL - padR || 1)) * (xMax - xMin));
  }

  return (
    <div style={{ width: "100%", height: 560, display: "flex", flexDirection: "column" }}>
      <style>{`@keyframes eq-pulse { 0%,100% { transform: scale(1); opacity: .3 } 50% { transform: scale(1.7); opacity: .08 } }`}</style>

      {/* ── Controls row ── */}
      <div style={{ display: "flex", alignItems: "center", gap: 6, height: 26 }}>
        {(["pct", "usd"] as const).map((m) => (
          <ChartBtn key={m} active={mode === m} onClick={() => setMode(m)}>
            {m === "pct" ? "%" : "$"}
          </ChartBtn>
        ))}
        <span style={{ width: 10 }} />
        {RANGES.map((r) => (
          <ChartBtn key={r.key} active={range === r.key} onClick={() => setRange(r.key)}>
            {r.key}
          </ChartBtn>
        ))}
        <span
          className="mono smallcaps"
          style={{ marginLeft: "auto", fontSize: 9, letterSpacing: "0.18em", color: "var(--ink-faint)" }}
        >
          {new Date(first.t).toLocaleDateString("en-US", { month: "short", day: "numeric" })} —{" "}
          {new Date(last.t).toLocaleDateString("en-US", { month: "short", day: "numeric" })} ·{" "}
          {full.length.toLocaleString()} marks
        </span>
      </div>

      {/* ── Stats strip (selected window) ── */}
      <div
        className="mono"
        style={{
          display: "flex",
          gap: 22,
          alignItems: "baseline",
          height: 36,
          fontSize: 11,
          flexWrap: "nowrap",
          overflow: "hidden",
        }}
      >
        <Stat label="Return" value={fmtPctSigned(derived.portRet)} tone={derived.portRet} />
        <Stat label="S&P 500" value={fmtPctSigned(derived.spyRet)} tone={derived.spyRet} />
        <Stat
          label="Alpha"
          value={`${derived.portRet - derived.spyRet >= 0 ? "+" : "−"}${Math.abs((derived.portRet - derived.spyRet) * 100).toFixed(2)} pts`}
          tone={derived.portRet - derived.spyRet}
        />
        <Stat label="Max DD" value={fmtPctSigned(derived.maxDD)} tone={derived.maxDD} />
        {derived.vol != null && (
          <Stat label="Vol (ann.)" value={`${(derived.vol * 100).toFixed(1)}%`} tone={0} />
        )}
        {derived.best && (
          <Stat
            label={`Best ${shortDay(derived.best.t)}`}
            value={fmtPctSigned(derived.best.r)}
            tone={1}
          />
        )}
        {derived.worst && (
          <Stat
            label={`Worst ${shortDay(derived.worst.t)}`}
            value={fmtPctSigned(derived.worst.r)}
            tone={-1}
          />
        )}
      </div>

      {/* ── Chart ── */}
      <div ref={ref} style={{ position: "relative", width: "100%", flex: 1, minHeight: 0 }}>
        <svg
          width="100%"
          height="100%"
          onMouseMove={onMove}
          onMouseLeave={() => setHoverT(null)}
          style={{ cursor: "crosshair", display: "block" }}
        >
          <defs>
            <linearGradient id="eqFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--emerald)" stopOpacity="0.28" />
              <stop offset="55%" stopColor="var(--emerald)" stopOpacity="0.08" />
              <stop offset="100%" stopColor="var(--emerald)" stopOpacity="0" />
            </linearGradient>
            <linearGradient id="ddFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--rose)" stopOpacity="0.05" />
              <stop offset="100%" stopColor="var(--rose)" stopOpacity="0.35" />
            </linearGradient>
            <filter id="eqGlow" x="-50%" y="-50%" width="200%" height="200%">
              <feGaussianBlur stdDeviation="2.5" result="blur" />
              <feMerge>
                <feMergeNode in="blur" />
                <feMergeNode in="SourceGraphic" />
              </feMerge>
            </filter>
          </defs>

          {/* grid + y labels */}
          {yTicks.map((v, i) => (
            <g key={`yt-${i}`}>
              <line
                x1={padL}
                x2={w - padR}
                y1={yScale(v)}
                y2={yScale(v)}
                stroke="var(--rule-hair)"
                strokeDasharray="1 4"
              />
              <text
                x={w - padR + 8}
                y={yScale(v) + 3}
                fontFamily="var(--font-jetbrains), monospace"
                fontSize="10"
                fill="var(--ink-muted)"
              >
                {fmtVal(v)}
              </text>
            </g>
          ))}

          {/* zero / base reference */}
          {(() => {
            const baseV = mode === "pct" ? 0 : first.eq;
            if (baseV < yMin || baseV > yMax) return null;
            return (
              <line
                x1={padL}
                x2={w - padR}
                y1={yScale(baseV)}
                y2={yScale(baseV)}
                stroke="var(--ink-muted)"
                strokeOpacity="0.55"
                strokeDasharray="2 5"
              />
            );
          })()}

          {/* x labels */}
          {xTicks.map((tt, i) => (
            <text
              key={`xt-${i}`}
              x={xScale(tt)}
              y={svgH - 6}
              fontFamily="var(--font-jetbrains), monospace"
              fontSize="10"
              fill="var(--ink-muted)"
              textAnchor="middle"
            >
              {fmtTick(tt)}
            </text>
          ))}

          {/* SPY comparator */}
          <path d={spyPath} stroke="var(--rose)" strokeWidth="1.2" strokeDasharray="4 4" fill="none" opacity="0.75" />

          {/* Equity area + line */}
          <path d={eqArea} fill="url(#eqFill)" />
          <path d={eqPath} stroke="var(--emerald)" strokeWidth="2" fill="none" filter="url(#eqGlow)" />

          {/* window high / low ticks */}
          <HiLoMark
            x={xScale(derived.hi.t)}
            y={yScale(toVal(derived.hi))}
            label={`H ${fmtVal(toVal(derived.hi))}`}
            above
            w={w}
            padR={padR}
          />
          <HiLoMark
            x={xScale(derived.lo.t)}
            y={yScale(toVal(derived.lo))}
            label={`L ${fmtVal(toVal(derived.lo))}`}
            w={w}
            padR={padR}
          />

          {/* right-edge live badges */}
          <Badge x={w - padR + 4} y={badgeEqY} text={fmtVal(lastVal)} fill="var(--emerald)" />
          <Badge x={w - padR + 4} y={badgeSpyY} text={fmtVal(lastSpy)} fill="var(--rose)" />

          {/* now marker — CSS pulse, no re-render loop */}
          <g transform={`translate(${xScale(last.t)},${yScale(lastVal)})`}>
            <circle
              r="9"
              fill={up ? "var(--lime)" : "var(--rose)"}
              style={{
                transformBox: "fill-box",
                transformOrigin: "center",
                animation: "eq-pulse 2.2s ease-in-out infinite",
              }}
            />
            <circle
              r="3.5"
              fill={up ? "var(--lime)" : "var(--rose)"}
              style={{ filter: `drop-shadow(0 0 8px ${up ? "var(--lime-glow)" : "var(--loss-glow)"})` }}
            />
          </g>

          {/* ── drawdown underwater band ── */}
          <line x1={padL} x2={w - padR} y1={ddTop} y2={ddTop} stroke="var(--rule-hair)" />
          <path d={ddArea} fill="url(#ddFill)" />
          <path d={ddPath} stroke="var(--rose)" strokeWidth="1" fill="none" opacity="0.8" />
          <text
            x={padL + 2}
            y={ddTop + 11}
            fontFamily="var(--font-jetbrains), monospace"
            fontSize="8.5"
            fill="var(--ink-faint)"
            style={{ letterSpacing: "0.18em" }}
          >
            DRAWDOWN
          </text>
          <text
            x={w - padR + 8}
            y={ddScale(derived.maxDD) + 3}
            fontFamily="var(--font-jetbrains), monospace"
            fontSize="9"
            fill="var(--rose)"
          >
            {fmtPctSigned(derived.maxDD)}
          </text>

          {/* crosshair */}
          {hover && (
            <g>
              <line
                x1={xScale(hover.t)}
                x2={xScale(hover.t)}
                y1={padT}
                y2={svgH - xAxisH}
                stroke="var(--cyan)"
                strokeDasharray="3 4"
                strokeOpacity="0.6"
              />
              <line
                x1={padL}
                x2={w - padR}
                y1={yScale(toVal(hover))}
                y2={yScale(toVal(hover))}
                stroke="var(--cyan)"
                strokeDasharray="1 5"
                strokeOpacity="0.35"
              />
              <circle cx={xScale(hover.t)} cy={yScale(toVal(hover))} r="4.5" fill="var(--bg-0)" stroke="var(--emerald)" strokeWidth="2" />
              <circle cx={xScale(hover.t)} cy={yScale(toSpy(hover))} r="3.5" fill="var(--bg-0)" stroke="var(--rose)" strokeWidth="1.5" />
            </g>
          )}

          {/* legend */}
          <g transform={`translate(${padL + 8}, ${padT + 8})`} fontFamily="var(--font-jetbrains), monospace" fontSize="10">
            <rect x="-4" y="-10" width="150" height="20" fill="var(--bg-1)" opacity="0.7" rx="3" />
            <line x1="0" x2="14" y1="0" y2="0" stroke="var(--emerald)" strokeWidth="2" />
            <text x="20" y="3" fill="var(--ink)">portfolio</text>
            <line x1="74" x2="88" y1="0" y2="0" stroke="var(--rose)" strokeDasharray="3 3" />
            <text x="94" y="3" fill="var(--ink-muted)">S&amp;P 500</text>
          </g>
        </svg>

        {/* tooltip */}
        {hover && (
          <div
            className="mono panel"
            style={{
              position: "absolute",
              left: Math.min(Math.max(xScale(hover.t) - 100, 8), w - 230),
              top: 8,
              padding: "9px 13px",
              fontSize: 11,
              lineHeight: 1.65,
              pointerEvents: "none",
              boxShadow: "0 10px 30px rgba(0,0,0,0.5), 0 0 20px var(--cyan-glow)",
            }}
          >
            <div style={{ color: "var(--ink-muted)", fontSize: 10 }}>
              {new Date(hover.t).toLocaleString("en-US", {
                month: "short",
                day: "numeric",
                hour: "numeric",
                minute: "2-digit",
              })}
            </div>
            <div style={{ fontWeight: 700, color: "var(--emerald)" }}>
              PORT {fmtUSDShort(hover.eq)}{" "}
              <span style={{ fontWeight: 400 }}>({fmtPctSigned(hover.eq / first.eq - 1)})</span>
            </div>
            <div style={{ color: "var(--rose)" }}>
              SPY {fmtPctSigned(hover.spy / first.spy - 1)}
            </div>
            <div style={{ color: "var(--ink-muted)" }}>
              SPREAD{" "}
              {(() => {
                const s = hover.eq / first.eq - hover.spy / first.spy;
                return `${s >= 0 ? "+" : "−"}${Math.abs(s * 100).toFixed(2)} pts`;
              })()}
              {hoverDD && <> · DD {fmtPctSigned(hoverDD.v)}</>}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

// ── helpers ──────────────────────────────────────────────────────────────

/** Min-max decimation: preserves visual extremes with ≤ ~2·(target/2) points. */
function decimate<T extends { t: number }>(pts: T[], val: (p: T) => number, target = 480): T[] {
  if (pts.length <= target) return pts;
  const bucket = Math.ceil(pts.length / (target / 2));
  const out: T[] = [];
  for (let i = 0; i < pts.length; i += bucket) {
    const end = Math.min(i + bucket, pts.length);
    let lo = pts[i];
    let hi = pts[i];
    for (let j = i; j < end; j++) {
      if (val(pts[j]) < val(lo)) lo = pts[j];
      if (val(pts[j]) > val(hi)) hi = pts[j];
    }
    if (lo === hi) out.push(lo);
    else out.push(...(lo.t <= hi.t ? [lo, hi] : [hi, lo]));
  }
  if (out[out.length - 1] !== pts[pts.length - 1]) out.push(pts[pts.length - 1]);
  return out;
}

function linePath<T>(pts: T[], x: (p: T) => number, y: (p: T) => number): string {
  let d = "";
  for (let i = 0; i < pts.length; i++) {
    d += `${i === 0 ? "M" : "L"}${x(pts[i]).toFixed(2)},${y(pts[i]).toFixed(2)} `;
  }
  return d.trim();
}

/** Round tick values to 1/2/5×10ᵏ steps so axis labels read clean. */
function niceTicks(min: number, max: number, count: number): number[] {
  const span = max - min || 1;
  const step0 = span / count;
  const mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 5, 10].map((m) => m * mag).find((s) => s >= step0) ?? 10 * mag;
  const out: number[] = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-6; v += step) out.push(v);
  return out;
}

function nearest<T extends { t: number }>(pts: T[], t: number): T {
  let lo = 0;
  let hi = pts.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (pts[mid].t < t) lo = mid;
    else hi = mid;
  }
  return t - pts[lo].t <= pts[hi].t - t ? pts[lo] : pts[hi];
}

const fmtPctSigned = (v: number) =>
  `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(2)}%`;

const shortDay = (t: number) =>
  new Date(t).toLocaleDateString("en-US", { month: "short", day: "numeric" });

function ChartBtn({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      className="mono smallcaps"
      style={{
        fontSize: 10,
        letterSpacing: "0.14em",
        padding: "3px 9px",
        cursor: "pointer",
        background: active ? "var(--emerald)" : "transparent",
        color: active ? "var(--bg-0)" : "var(--ink-muted)",
        border: `1px solid ${active ? "var(--emerald)" : "var(--rule-hair)"}`,
        borderRadius: 2,
      }}
    >
      {children}
    </button>
  );
}

function Stat({ label, value, tone }: { label: string; value: string; tone: number }) {
  const color = tone > 0 ? "var(--gain)" : tone < 0 ? "var(--loss)" : "var(--ink)";
  return (
    <span style={{ whiteSpace: "nowrap" }}>
      <span
        className="smallcaps"
        style={{ fontSize: 9, letterSpacing: "0.18em", color: "var(--ink-faint)", marginRight: 7 }}
      >
        {label}
      </span>
      <span className="tabular-nums" style={{ color, fontWeight: 600 }}>
        {value}
      </span>
    </span>
  );
}

function Badge({ x, y, text, fill }: { x: number; y: number; text: string; fill: string }) {
  return (
    <g transform={`translate(${x},${y})`}>
      <rect x="0" y="-8.5" width="66" height="17" fill={fill} rx="2" />
      <text
        x="33"
        y="3.5"
        textAnchor="middle"
        fontFamily="var(--font-jetbrains), monospace"
        fontSize="10"
        fontWeight="700"
        fill="var(--bg-0)"
      >
        {text}
      </text>
    </g>
  );
}

function HiLoMark({
  x,
  y,
  label,
  above = false,
  w,
  padR,
}: {
  x: number;
  y: number;
  label: string;
  above?: boolean;
  w: number;
  padR: number;
}) {
  const tx = Math.min(Math.max(x + 6, 40), w - padR - 70);
  return (
    <g>
      <line x1={x} x2={x} y1={y} y2={y + (above ? -7 : 7)} stroke="var(--ink-muted)" strokeWidth="1" />
      <text
        x={tx}
        y={y + (above ? -11 : 17)}
        fontFamily="var(--font-jetbrains), monospace"
        fontSize="9"
        fill="var(--ink-muted)"
      >
        {label}
      </text>
    </g>
  );
}
