"use client";

/**
 * Shared bits of the agent-control UI: the one /agent/state query, the
 * notify/sound preferences (localStorage, live across components), the focus
 * mode hold, and the ledger-kind vocabulary every surface (ACTV, WIRE,
 * toasts) labels events with.
 */
import { useEffect, useSyncExternalStore } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { agent, type AgentEvent } from "@/lib/api";
import css from "./agent.module.css";

// ── /agent/state ─────────────────────────────────────────────────────────

/** PAUSE, modes, pending count, newest event id. AgentLayer invalidates it on
 *  every new event, so the slow poll is only a fallback. */
export function useAgentState() {
  return useQuery({ queryKey: ["agent-state"], queryFn: agent.agentState, refetchInterval: 30_000, retry: false });
}

/** Everything a decided proposal / a mode or pause change can move. */
export function invalidateAgent(qc: QueryClient, orders = false) {
  for (const k of ["agent-state", "agent-events", "proposals", "wire"]) void qc.invalidateQueries({ queryKey: [k] });
  if (orders) for (const k of ["positions", "summary", "trades", "risk", "history"]) void qc.invalidateQueries({ queryKey: [k] });
}

// ── preferences ──────────────────────────────────────────────────────────

export const NOTIFY_KEY = "cromaz_notify";
export const SOUND_KEY = "cromaz_sound";
const PREF_EVT = "cromaz:pref";

export function readPref(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function setPref(key: string, value: "on" | "off") {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage blocked — the toggle just won't persist */
  }
  window.dispatchEvent(new Event(PREF_EVT));
}

function subscribe(cb: () => void) {
  window.addEventListener("storage", cb);
  window.addEventListener(PREF_EVT, cb);
  return () => {
    window.removeEventListener("storage", cb);
    window.removeEventListener(PREF_EVT, cb);
  };
}

/** True when the pref is "on" (both default off). */
export function usePref(key: string): boolean {
  return useSyncExternalStore(subscribe, () => readPref(key) === "on", () => false);
}

export type NotifyPermission = NotificationPermission | "unsupported";
const permission = (): NotifyPermission => (typeof Notification === "undefined" ? "unsupported" : Notification.permission);

/** Browser notification permission, re-read whenever a pref changes (the
 *  settings UI dispatches one after requestPermission resolves). */
export function useNotifyPermission(): NotifyPermission {
  return useSyncExternalStore(subscribe, permission, () => "default");
}

/** Ask for permission (must run inside a user click) and turn notifications on if granted. */
export async function enableNotifications(): Promise<NotifyPermission> {
  if (typeof Notification === "undefined") return "unsupported";
  let p = Notification.permission;
  if (p === "default") {
    try {
      p = await Notification.requestPermission();
    } catch {
      p = Notification.permission;
    }
  }
  setPref(NOTIFY_KEY, p === "granted" ? "on" : "off");
  return p;
}

// ── focus mode ───────────────────────────────────────────────────────────
// `<html data-focus="1">` while the Desk streams or a confirm/approval card is
// open; the motion layer dims the chrome. Counted, so the Desk and a queue
// card releasing in either order never clear each other's hold.

let holds = 0;
export function holdFocus(): () => void {
  holds += 1;
  document.documentElement.dataset.focus = "1";
  let released = false;
  return () => {
    if (released) return;
    released = true;
    holds = Math.max(0, holds - 1);
    if (!holds) delete document.documentElement.dataset.focus;
  };
}

export function useFocusHold(active: boolean) {
  useEffect(() => (active ? holdFocus() : undefined), [active]);
}

// ── ledger vocabulary ────────────────────────────────────────────────────

export type KindGroup = "ORD" | "PROP" | "CHK" | "RULE" | "RUN" | "CTRL" | "ISSUE";
export const GROUPS: { value: KindGroup; title: string }[] = [
  { value: "ORD", title: "Orders" },
  { value: "PROP", title: "Proposals, approvals, declines, expiries" },
  { value: "CHK", title: "Checked — the agent looked and did not trade" },
  { value: "RULE", title: "Alert, Loop and brief-trigger fires" },
  { value: "RUN", title: "Routine starts and ends" },
  { value: "CTRL", title: "PAUSE, resume, approval-mode changes" },
  { value: "ISSUE", title: "Errors, cap refusals, strategy drift" },
];

const KINDS: Record<string, { code: string; group: KindGroup; label: string }> = {
  proposal: { code: "PROP", group: "PROP", label: "Proposal — waiting for approval" },
  approved: { code: "APPR", group: "PROP", label: "Proposal approved" },
  declined: { code: "DECL", group: "PROP", label: "Proposal declined" },
  expired: { code: "EXPD", group: "PROP", label: "Proposal expired unapproved" },
  order: { code: "ORD", group: "ORD", label: "Order submitted" },
  checked: { code: "CHK", group: "CHK", label: "Checked — no order" },
  alert: { code: "ALRT", group: "RULE", label: "Alert fired" },
  loop: { code: "LOOP", group: "RULE", label: "Loop fired" },
  brief: { code: "BRF", group: "RULE", label: "Brief trigger fired" },
  pause: { code: "PAUS", group: "CTRL", label: "Agent paused" },
  resume: { code: "RESM", group: "CTRL", label: "Agent resumed" },
  mode: { code: "MODE", group: "CTRL", label: "Approval mode changed" },
  run_start: { code: "RUN", group: "RUN", label: "Routine started" },
  run_end: { code: "END", group: "RUN", label: "Routine finished" },
  drift: { code: "DRFT", group: "ISSUE", label: "Strategy drift" },
  error: { code: "ERR", group: "ISSUE", label: "Error or cap refusal" },
};

export const kindMeta = (k: string) => KINDS[k] ?? { code: k.slice(0, 4).toUpperCase(), group: "ISSUE" as KindGroup, label: k };

/** Severity → status color. Never up/down: 0 is the AI layer (cyan), 1 watch, ≥2 action. */
export const sevColor = (sev: number) => (sev >= 2 ? "var(--alert)" : sev === 1 ? "var(--warn)" : "var(--cyan)");

/** An event's status color: severity, except routine fills (ledger severity 1
 *  so they notify) are not a watch state — neutral; a stop sale (3) stays violet;
 *  "checked, no order" is never a status. */
export const evColor = (e: Pick<AgentEvent, "kind" | "severity">) =>
  e.kind === "checked" ? "var(--ink-3)" : e.kind === "order" && e.severity < 3 ? "var(--ink-2)" : sevColor(e.severity);

export function KindTag({ kind, color, title }: { kind: string; color?: string; title?: string }) {
  const m = kindMeta(kind);
  return (
    <span className={css.kind} style={color ? { color, borderColor: color } : undefined} title={title ?? m.label}>
      {m.code}
    </span>
  );
}

/** "loop:12" → "LOOP #12", "proposal:5" → "PROP #5", routine names as-is. */
export function srcLabel(src: string | null | undefined): string {
  if (!src) return "system";
  const m = /^(loop|alert|proposal):(\d+)$/.exec(src);
  if (m) return `${m[1] === "proposal" ? "PROP" : m[1].toUpperCase()} #${m[2]}`;
  return src === "sync" ? "stop sync" : src;
}

/** Where clicking an event goes: proposals to the queue, anything with a symbol to its screen. */
export function eventHref(e: Pick<AgentEvent, "kind" | "symbol">): string {
  if (e.kind === "proposal") return "/agent";
  return e.symbol ? `/security/${encodeURIComponent(e.symbol)}` : "/agent";
}

/** "2h 14m" / "9m" / "45s" until `iso`; null when past. */
export function eta(iso: string, now: number): string | null {
  const s = Math.floor((new Date(iso).getTime() - now) / 1000);
  if (s <= 0) return null;
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}

/** Fraction → "4.8%" (no sign: a level, not a change). */
export const pct = (v: number | null | undefined, d = 1) => (v == null || !Number.isFinite(v) ? "—" : `${(v * 100).toFixed(d)}%`);

/** Fire a "prefill the Desk" request — ChatDock opens with the text. */
export function prefillDesk(text: string) {
  window.dispatchEvent(new CustomEvent("cromaz:desk-prefill", { detail: { text } }));
}
