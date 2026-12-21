"use client";

/**
 * The agent layer — one event pump for the whole app (mounted once in the
 * root layout):
 *
 *  1. Starts from /agent/state's `last_event_id` (history never toasts), then
 *     polls /agent/events?since= every 5 s, backing off to 60 s while the API
 *     is down (no error spam — a failed poll just waits longer).
 *  2. Each new event → `window` CustomEvent("cromaz:agent-event") for the
 *     motion layer, invalidation of the queries it moves, a toast, a browser
 *     notification (opt-in, background tab only) and a sound cue (opt-in).
 *
 * Polling keeps running while the tab is hidden — that is exactly when a
 * notification matters.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { agent, type AgentEvent } from "@/lib/api";
import { etHM } from "@/components/term/feedKit";
import { playCue, unlockAudio, type Cue } from "./sound";
import { KindTag, NOTIFY_KEY, SOUND_KEY, evColor, eventHref, kindMeta, readPref, srcLabel } from "./shared";
import css from "./agent.module.css";

const POLL_MS = 5_000;
const MAX_BACKOFF_MS = 60_000;
const TOAST_MS = 7_000;
const MAX_TOASTS = 4;
/** Ledger noise that belongs in ACTV, not in a toast. */
const QUIET = new Set(["run_start", "checked"]);

/** Query prefixes each event kind can move. */
function staleKeys(evs: AgentEvent[]): string[] {
  const keys = new Set(["agent-state", "agent-events", "wire"]);
  for (const e of evs) {
    if (["proposal", "approved", "declined", "expired", "error"].includes(e.kind)) keys.add("proposals");
    if (["alert", "loop", "brief", "checked"].includes(e.kind)) {
      keys.add("rules");
      keys.add("rules-log");
    }
    if (e.kind === "order" || e.kind === "approved") ["positions", "summary", "trades", "risk", "history", "brief"].forEach((k) => keys.add(k));
    if (e.kind === "run_end") ["llm-runs", "bot-status"].forEach((k) => keys.add(k));
  }
  return [...keys];
}

/** One cue per batch, the most urgent. */
function cueFor(evs: AgentEvent[]): Cue | null {
  const order: Cue[] = ["stop", "pause", "approval", "fill", "alert"];
  const hits = new Set<Cue>();
  for (const e of evs) {
    if (e.kind === "order") hits.add(e.source === "sync" ? "stop" : "fill");
    else if (e.kind === "proposal") hits.add("approval");
    else if (e.kind === "pause") hits.add("pause");
    else if (e.kind === "alert" || e.kind === "loop" || e.kind === "brief") hits.add("alert");
  }
  return order.find((c) => hits.has(c)) ?? null;
}

export function notifyEvent(ev: Pick<AgentEvent, "id" | "kind" | "title" | "symbol" | "detail">, go: (href: string) => void) {
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
  try {
    const n = new Notification(`${kindMeta(ev.kind).code} · ${ev.title}`, {
      body: [ev.symbol, ev.detail].filter(Boolean).join(" — ").slice(0, 200),
      tag: `cromaz-${ev.id}`,
      icon: "/cromaz-logo.png",
    });
    n.onclick = () => {
      window.focus();
      go(eventHref(ev));
      n.close();
    };
  } catch {
    /* some platforms only allow notifications from a service worker */
  }
}

export function AgentLayer() {
  const qc = useQueryClient();
  const router = useRouter();
  const routerRef = useRef(router);
  useEffect(() => {
    routerRef.current = router;
  }, [router]);
  const [toasts, setToasts] = useState<AgentEvent[]>([]);
  const dismiss = useCallback((id: number) => setToasts((ts) => ts.filter((t) => t.id !== id)), []);

  // ── the pump ──
  useEffect(() => {
    let alive = true;
    let last: number | null = null;
    let delay = POLL_MS;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const go = (href: string) => routerRef.current.push(href);

    const handle = (asc: AgentEvent[]) => {
      for (const e of asc) window.dispatchEvent(new CustomEvent("cromaz:agent-event", { detail: e }));
      for (const k of staleKeys(asc)) void qc.invalidateQueries({ queryKey: [k] });
      const loud = asc.filter((e) => !QUIET.has(e.kind));
      if (loud.length) setToasts((ts) => [...ts, ...loud].slice(-MAX_TOASTS));
      // OS notifications only when the terminal isn't in front — toasts cover that case.
      if (readPref(NOTIFY_KEY) === "on" && (document.hidden || !document.hasFocus())) {
        asc
          .filter((e) => e.kind === "proposal" || e.severity >= 1)
          .slice(-3)
          .forEach((e) => notifyEvent(e, go));
      }
      const cue = readPref(SOUND_KEY) === "on" ? cueFor(asc) : null;
      if (cue) playCue(cue);
    };

    const tick = async () => {
      try {
        if (last == null) {
          const st = await agent.agentState();
          last = st.last_event_id;
          qc.setQueryData(["agent-state"], st);
        } else {
          const { events } = await agent.agentEvents(last, 500);
          if (events.length) {
            const asc = [...events].sort((a, b) => a.id - b.id);
            last = asc[asc.length - 1].id;
            if (alive) handle(asc);
          }
        }
        delay = POLL_MS;
      } catch {
        delay = Math.min(MAX_BACKOFF_MS, delay * 2);
      }
      if (alive) timer = setTimeout(tick, delay);
    };
    void tick();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [qc]);

  // ── bells from the motion layer ──
  useEffect(() => {
    const onBell = (e: Event) => {
      if (readPref(SOUND_KEY) !== "on") return;
      playCue((e as CustomEvent<{ kind?: string }>).detail?.kind === "close" ? "close" : "open");
    };
    window.addEventListener("cromaz:bell", onBell);
    return () => window.removeEventListener("cromaz:bell", onBell);
  }, []);

  // ── create the AudioContext on the first gesture once sound is on ──
  useEffect(() => {
    const onGesture = () => {
      if (readPref(SOUND_KEY) === "on") unlockAudio();
    };
    window.addEventListener("pointerdown", onGesture, true);
    window.addEventListener("keydown", onGesture, true);
    return () => {
      window.removeEventListener("pointerdown", onGesture, true);
      window.removeEventListener("keydown", onGesture, true);
    };
  }, []);

  if (!toasts.length) return null;
  return (
    <div className={css.toasts} aria-live="polite" aria-label="Agent notifications" data-testid="agent-toasts">
      {toasts.map((t) => (
        <Toast key={t.id} ev={t} onClose={dismiss} onGo={(href) => router.push(href)} />
      ))}
    </div>
  );
}

function Toast({ ev, onClose, onGo }: { ev: AgentEvent; onClose: (id: number) => void; onGo: (href: string) => void }) {
  const [hover, setHover] = useState(false);
  const left = useRef(TOAST_MS);
  // Hover pauses the countdown; leaving resumes it with the time that was left.
  useEffect(() => {
    if (hover) return;
    const started = Date.now();
    const t = setTimeout(() => onClose(ev.id), left.current);
    return () => {
      clearTimeout(t);
      left.current = Math.max(800, left.current - (Date.now() - started));
    };
  }, [hover, onClose, ev.id]);
  const color = evColor(ev);
  const side = /^(MANUAL |STOP )?(BUY|SELL|SOLD)\b/.exec(ev.title)?.[2];
  return (
    <div
      className={css.toast}
      style={{ borderLeftColor: color }}
      data-sev={ev.severity}
      data-hover={hover || undefined}
      role="button"
      tabIndex={0}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      onClick={() => {
        onGo(eventHref(ev));
        onClose(ev.id);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          onGo(eventHref(ev));
          onClose(ev.id);
        }
      }}
    >
      <div className={css.toastHead}>
        <KindTag kind={ev.kind} color={color} />
        <span className={css.toastTitle} title={ev.title}>
          {/* Order side is direction — the one place a toast uses up/down. */}
          {side ? (
            <>
              <span className={side === "BUY" ? "up" : "down"} style={{ fontWeight: 600 }}>
                {ev.title.slice(0, ev.title.indexOf(side) + side.length)}
              </span>
              {ev.title.slice(ev.title.indexOf(side) + side.length)}
            </>
          ) : (
            ev.title
          )}
        </span>
        <button
          type="button"
          className={css.toastX}
          aria-label="Dismiss"
          onClick={(e) => {
            e.stopPropagation();
            onClose(ev.id);
          }}
        >
          ×
        </button>
      </div>
      <div className={css.toastMeta}>
        {ev.symbol && <span style={{ color: "var(--ink)" }}>{ev.symbol}</span>}
        <span>{srcLabel(ev.source)}</span>
        <span>{etHM(ev.at)} ET</span>
        <span className={css.toastGo}>{ev.kind === "proposal" ? "review in AGNT ›" : ev.symbol ? "open ›" : "AGNT ›"}</span>
      </div>
      {ev.detail && <div className={css.toastDetail}>{ev.detail}</div>}
      <span className={css.toastLife} style={{ animationDuration: `${TOAST_MS}ms` }} />
    </div>
  );
}
