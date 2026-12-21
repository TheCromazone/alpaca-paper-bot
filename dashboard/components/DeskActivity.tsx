"use client";

import { useState } from "react";
import { ThinkingOrb, type OrbState } from "thinking-orbs";
import { useNow } from "@/lib/useNow";
import type { ReviewResult } from "@/lib/api";
import { ReviewTile } from "./agent/Queue";

/**
 * The Desk's "train of thought" — everything between a question and its
 * answer, rendered the way Codex / Claude Code show work in progress:
 *
 * - TurnStatus   — orb + shimmering verb + elapsed timer for the live phase.
 * - ThinkingBlock — reasoning streams live behind a breathing spine, then
 *                   collapses to "Thought for 6s · 120 words" (click to open).
 * - ToolCard     — one card per tool call with a glyph animated per tool
 *                   family while it runs (scan / candles / radar / drawing
 *                   line / arrow / pulse ring), a check that draws itself on
 *                   success, a shake on error, and the elapsed time.
 * - TurnFooter   — "4 steps · 12s" once the turn settles.
 *
 * All motion is CSS (globals.css `.desk-*`), transform/opacity + SVG stroke
 * draws, entrance 200ms on the house curve; globals' reduced-motion rule
 * freezes it to static frames.
 */

export type Family = "read" | "market" | "search" | "chart" | "nav" | "write";
export type Phase = Family | "thinking" | "composing";

const FAMILY: Record<string, Family> = {
  get_bot_status: "read", get_portfolio: "read", get_recent_trades: "read", get_llm_runs: "read",
  get_job_runs: "read", list_open_orders: "read", read_memory: "read", get_equity_history: "read",
  get_price_history: "read", get_performance_stats: "read", get_signal_study: "read",
  get_quotes: "market", get_market_regime: "market", get_quant_scores: "market", get_market_snapshot: "market", get_upcoming_earnings: "market",
  web_search: "search", fetch_page: "search", get_recent_news: "search", get_signals: "search",
  get_politician_trades: "search", lookup_company: "search",
  show_chart: "chart", open_page: "nav",
  place_trade: "write", place_trades: "write", set_risk_appetite: "write", set_trailing_stop: "write", cancel_order: "write",
  append_research_note: "write", edit_strategy: "write", run_routine: "write",
  // agent control plane (chat_tools_agent) — names are the contract in docs/superpowers/specs/2026-10-14-agentic-cinematic-design.md
  get_agent_activity: "read", list_proposals: "read", review_trade: "market",
  approve_proposal: "write", decline_proposal: "write", set_agent_pause: "write", set_approval_mode: "write",
  // alerts / Loops / brief triggers (chat_tools_rules)
  list_rules: "read", test_rule: "market",
  create_alert: "write", create_loop: "write", create_brief_trigger: "write", set_rule_status: "write",
  // intelligence (chat_tools_intel)
  get_digest: "read", get_attribution: "read", get_drift_report: "read", get_timeline: "read", screen_stocks: "search",
  // research lab (chat_tools_lab)
  replay_run: "read", run_backtest: "chart", get_sleeves: "read",
};

export function familyOf(name: string, write?: boolean): Family {
  return FAMILY[name] ?? (write ? "write" : "read");
}

// Product phase → the orb's six shipped states (truthful mapping, per the
// thinking-orbs contract: lookups search, reasoning solves, charts shape).
const ORB: Record<Phase, OrbState> = {
  thinking: "solving", composing: "composing",
  read: "working", market: "working", nav: "working", write: "working",
  search: "searching", chart: "shaping",
};

const fmtSecs = (s: number) => (s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`);
const fmtMs = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)} ms`);

export type ThinkingItem = { k: "thinking"; text: string; startedAt?: number; endedAt?: number };
export type ToolItem = {
  k: "tool";
  id: string;
  name: string;
  label: string;
  status: "start" | "done" | "error";
  message?: string;
  write?: boolean;
  startedAt?: number;
  endedAt?: number;
  ms?: number;
};

// ---------------------------------------------------------------------------

export function TurnStatus({ phase, label, since }: { phase: Phase; label: string; since?: number }) {
  const now = useNow();
  const secs = now && since ? Math.max(0, Math.floor((now - since) / 1000)) : 0;
  return (
    <div className="desk-status" role="status" aria-live="polite" data-testid="desk-status" data-phase={phase}>
      <ThinkingOrb state={ORB[phase]} size={20} theme="dark" aria-hidden="true" />
      <span className="desk-shimmer">{label}</span>
      <span className="desk-timer">{fmtSecs(secs)}</span>
    </div>
  );
}

export function ThinkingBlock({ it, live }: { it: ThinkingItem; live: boolean }) {
  const [open, setOpen] = useState(false);
  const words = it.text.trim().split(/\s+/).filter(Boolean).length;
  if (live) {
    return (
      <div className="desk-think live" data-testid="desk-thinking">
        <div className="desk-think-head">
          <span className="desk-shimmer">Thinking</span>
          <span className="desk-timer">{words} words</span>
        </div>
        <div className="desk-think-stream">
          <pre>{it.text}</pre>
        </div>
      </div>
    );
  }
  const secs = it.endedAt && it.startedAt ? Math.max(1, Math.round((it.endedAt - it.startedAt) / 1000)) : null;
  return (
    <div className={`desk-think${open ? " open" : ""}`} data-testid="desk-thinking">
      <button type="button" className="desk-think-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="desk-chev" />
        Thought{secs != null ? ` for ${fmtSecs(secs)}` : ""} · {words} words
      </button>
      {open && <pre className="desk-think-full">{it.text}</pre>}
    </div>
  );
}

// ---- glyphs ----------------------------------------------------------------

function Glyph({ fam }: { fam: Family }) {
  switch (fam) {
    case "read":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <line className="g-line" x1="3" y1="5" x2="17" y2="5" />
          <line className="g-line" x1="3" y1="10" x2="15" y2="10" />
          <line className="g-line" x1="3" y1="15" x2="12" y2="15" />
          <rect className="g-scan" x="2" y="3" width="16" height="2" rx="1" />
        </svg>
      );
    case "market":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          {[3, 7.5, 12, 16.5].map((x, i) => (
            <rect key={x} className="g-bar" x={x} y="3" width="2.4" height="14" rx="1" style={{ ["--i" as string]: i }} />
          ))}
        </svg>
      );
    case "search":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <circle className="g-line" cx="10" cy="10" r="7.5" fill="none" />
          <circle className="g-line" cx="10" cy="10" r="3.5" fill="none" />
          <path className="g-sweep" d="M10 10 L10 2.5 A7.5 7.5 0 0 1 16.5 6.2 Z" fill="currentColor" opacity="0.8" />
        </svg>
      );
    case "chart":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <line className="g-line" x1="3" y1="17" x2="17" y2="17" />
          <polyline className="g-path" points="3,14 7,9 10.5,11.5 14,5 17,7" />
        </svg>
      );
    case "nav":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <rect className="g-line" x="3" y="4" width="14" height="12" rx="2" fill="none" />
          <path className="g-arrow" d="M7 10 H13 M10.5 7.5 L13 10 L10.5 12.5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      );
    case "write":
      return (
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <circle className="g-pulse" cx="10" cy="10" r="7" />
          <circle className="g-pulse" cx="10" cy="10" r="7" style={{ animationDelay: "700ms" }} />
          <path d="M6.5 13.5 L13.2 6.8 M12 5.6 L14.4 8 M6.5 13.5 L6 14 L6.5 13.5 Z" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      );
  }
}

function Check() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path className="g-check" d="M4.5 10.5 L8.5 14.5 L15.5 6" />
    </svg>
  );
}

function Cross() {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true">
      <path className="g-cross" d="M6 6 L14 14 M14 6 L6 14" />
    </svg>
  );
}

export function ToolCard({ it }: { it: ToolItem }) {
  const now = useNow();
  const fam = familyOf(it.name, it.write);
  const running = it.status === "start";
  const secs = running && it.startedAt && now ? Math.floor((now - it.startedAt) / 1000) : 0;
  const took =
    it.ms != null ? fmtMs(it.ms) : it.endedAt && it.startedAt ? fmtMs(it.endedAt - it.startedAt) : null;
  const meta = [
    it.name.replace(/_/g, " "),
    running ? (secs > 0 ? fmtSecs(secs) : null) : took,
    it.status === "error" ? it.message : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <div className={`desk-tool ${fam} ${it.status}${it.write ? " write" : ""}`} data-testid="desk-tool" data-tool={it.name}>
      <span className="desk-glyph">{running ? <Glyph fam={fam} /> : it.status === "done" ? <Check /> : <Cross />}</span>
      <span className="desk-tool-body">
        <span className={`desk-tool-label${running ? " desk-shimmer" : ""}`}>{it.label}</span>
        <span className="desk-tool-meta" title={meta}>
          {meta}
        </span>
      </span>
    </div>
  );
}

// ---- review_trade → what-if tile ------------------------------------------

export type ReviewItem = { k: "review"; result: ReviewResult };

/** A review_trade tool result (object or JSON string) → ReviewResult, else null. */
export function asReview(raw: unknown): ReviewResult | null {
  let v = raw;
  if (typeof v === "string") {
    try {
      v = JSON.parse(v);
    } catch {
      return null;
    }
  }
  if (!v || typeof v !== "object") return null;
  const st = (v as { status?: unknown }).status;
  return st === "would_place" || st === "blocked" ? (v as ReviewResult) : null;
}

/** TrendSpider-style strategy tile in the transcript: within caps vs blocked. */
export function ReviewCard({ it }: { it: ReviewItem }) {
  return <ReviewTile result={it.result} />;
}

export function TurnFooter({ steps, secs }: { steps: number; secs: number }) {
  return (
    <div className="desk-footer" data-testid="desk-footer">
      ◆ {steps} step{steps === 1 ? "" : "s"} · {fmtSecs(secs)}
    </div>
  );
}
