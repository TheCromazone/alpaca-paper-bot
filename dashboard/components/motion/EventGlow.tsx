"use client";

/**
 * Event glow — answers window "cromaz:agent-event" (detail = Event from
 * /agent/events) with a brief edge pulse colored by severity: 0 info → cyan,
 * 1 watch → --warn, 2–3 act/breach → --alert. Never green/red. Stronger
 * treatments: "proposal" (needs approval — always the action color) gets a
 * double frame pulse with corner brackets; "order" a light sweep along the
 * top and bottom edges. Bursts collapse: at most one glow per 900 ms, the
 * strongest event of the burst wins. Off → nothing; calm → no sweeps.
 */
import { useEffect, useState } from "react";
import { motionNow } from "./settings";

type Tone = "info" | "warn" | "alert";
type GlowKind = "proposal" | "order" | "other";
type Glow = { id: number; tone: Tone; kind: GlowKind };

const WINDOW_MS = 900;
const LIFE_MS: Record<GlowKind, number> = { proposal: 2000, order: 1400, other: 1200 };
const rank = (g: Glow) => (g.kind === "proposal" ? 20 : g.kind === "order" ? 10 : 0) + (g.tone === "alert" ? 2 : g.tone === "warn" ? 1 : 0);

export function EventGlow() {
  const [glows, setGlows] = useState<Glow[]>([]);

  useEffect(() => {
    let id = 0;
    let last = -Infinity;
    let pending: Glow | null = null;
    let flush: ReturnType<typeof setTimeout> | undefined;
    const timers = new Set<ReturnType<typeof setTimeout>>();

    const show = (g: Glow) => {
      last = performance.now();
      setGlows((gs) => [...gs.slice(-2), g]);
      const t = setTimeout(() => {
        timers.delete(t);
        setGlows((gs) => gs.filter((x) => x.id !== g.id));
      }, LIFE_MS[g.kind]);
      timers.add(t);
    };

    const onEvent = (e: Event) => {
      if (motionNow() === "off") return;
      const d = ((e as CustomEvent).detail ?? {}) as { kind?: string; severity?: number };
      const kind: GlowKind = d.kind === "proposal" ? "proposal" : d.kind === "order" ? "order" : "other";
      const sev = kind === "proposal" ? Math.max(2, Number(d.severity) || 0) : Number(d.severity) || 0;
      const g: Glow = { id: ++id, kind, tone: sev >= 2 ? "alert" : sev === 1 ? "warn" : "info" };
      const since = performance.now() - last;
      if (since >= WINDOW_MS && !pending) return show(g);
      if (!pending || rank(g) > rank(pending)) pending = g;
      flush ??= setTimeout(
        () => {
          flush = undefined;
          const p = pending;
          pending = null;
          if (p) show(p);
        },
        Math.max(0, WINDOW_MS - since),
      );
    };

    window.addEventListener("cromaz:agent-event", onEvent);
    return () => {
      window.removeEventListener("cromaz:agent-event", onEvent);
      clearTimeout(flush);
      timers.forEach(clearTimeout);
    };
  }, []);

  return (
    <div className="mx-glows" aria-hidden="true">
      {glows.map((g) => (
        <div key={g.id} className="mx-glow" data-tone={g.tone} data-kind={g.kind} />
      ))}
    </div>
  );
}
