"use client";

/**
 * Auras (Robinhood Legend idiom), both pure tint, pointer-events none:
 *  · session aura — a radial tint at the top of the canvas by NY session
 *    (pre-market, open, after-hours, overnight, closed); crossfades on change
 *  · P&L edge aura — the bottom edge glows green/red with today's account
 *    move, alpha scaled by size, capped at 6%. Same number as the KPI strip's
 *    "P&L today" tile (todayPnl), read from the same query keys passively:
 *    this observer never polls, it rides the panels' refreshes.
 * Focus mode (html[data-focus="1"]) is pure CSS in globals.css.
 */
import { useQuery } from "@tanstack/react-query";
import type { CSSProperties } from "react";
import { api, term } from "@/lib/api";
import { marketSession, useNow } from "@/components/term/ui";
import { todayPnl } from "@/components/term/KpiStrip";

const PASSIVE = { refetchInterval: false, refetchOnMount: false, refetchOnWindowFocus: false, refetchOnReconnect: false } as const;

export type Session = "pre" | "open" | "after" | "overnight" | "closed";

export function sessionOf(now: number): Session {
  const s = marketSession(now);
  if (s.label === "Open") return "open";
  if (s.label === "Pre-mkt") return "pre";
  if (s.label === "After-hrs") return "after";
  // weekday nights say "opens in …"; weekends (and Friday night) "opens Mon"
  return s.detail.startsWith("opens in") ? "overnight" : "closed";
}

export function Aura() {
  const now = useNow(30_000);
  const summary = useQuery({ queryKey: ["summary"], queryFn: api.summary, ...PASSIVE });
  const risk = useQuery({ queryKey: ["risk"], queryFn: term.risk, ...PASSIVE });
  const day = todayPnl(summary.data, risk.data?.curve);

  // ≥ 1.5% move = full 6%; anything visible starts at a quarter of that
  const pct = day?.pct ?? 0;
  const a = Math.abs(pct) < 0.0005 ? 0 : 0.06 * Math.min(1, Math.max(0.25, Math.abs(pct) / 0.015));

  return (
    <div className="mx-aura" data-session={now ? sessionOf(now) : undefined} aria-hidden="true">
      <div className="mx-aura-top" />
      <div className="mx-aura-pnl" data-dir={pct >= 0 ? "up" : "down"} style={{ "--pnl-a": a } as CSSProperties} />
    </div>
  );
}
