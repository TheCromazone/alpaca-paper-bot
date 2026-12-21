"use client";

/**
 * Boot sequence — once per browser session (sessionStorage), ≤ 1.8 s, FULL
 * motion only, never on a hidden page. The hex mark draws on under an amber
 * scan line, then five status lines type in with real values (bot status,
 * agent state, session, book). Any key or click skips. The terminal renders
 * underneath the whole time; the overlay fades out into it while the panels
 * assemble. A timer, not an animation, removes it — it can't get stuck.
 */
import { useLayoutEffect, useState, type CSSProperties } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, get } from "@/lib/api";
import { fmtAge } from "@/lib/format";
import { marketSession, useNow } from "@/components/term/ui";
import { canAnimate, playEntrance } from "./settings";

const KEY = "cromaz_booted";
const HOLD_MS = 1350; // start fading out
const END_MS = 1800; // gone

type AgentState = { paused: boolean; modes?: Record<string, string>; pending?: number };
type Tone = "ink" | "dim" | "cyan" | "warn" | "alert";

let booting = false;
/** True while the boot overlay owns the first entrance (MotionLayer asks). */
export const isBooting = () => booting;
// Module scope so StrictMode's simulated unmount/remount resumes the same
// boot instead of reading the (already set) session flag and stranding it.
let startedAt = 0;

export function BootSequence() {
  const [phase, setPhase] = useState<"off" | "on" | "out">("off");

  // Layout effect: decide before the first paint so the terminal never
  // flashes up and then gets covered.
  useLayoutEffect(() => {
    if (!startedAt) {
      let seen = true;
      try {
        seen = sessionStorage.getItem(KEY) === "1";
        sessionStorage.setItem(KEY, "1");
      } catch {
        /* no storage → treat as seen; never boot in a loop */
      }
      if (seen || !canAnimate("full")) return;
      startedAt = performance.now();
    }
    const left = HOLD_MS - (performance.now() - startedAt);
    if (left < 0) return; // a later remount: the boot is over
    booting = true;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- must land before first paint
    setPhase("on");
    let done = false;
    const timers: ReturnType<typeof setTimeout>[] = [];
    const finish = (fadeMs: number) => {
      if (done) return;
      done = true;
      timers.forEach(clearTimeout);
      setPhase("out");
      playEntrance(); // panels assemble as the overlay lifts
      timers.push(
        setTimeout(() => {
          booting = false;
          setPhase("off");
        }, fadeMs),
      );
      removeEventListener("keydown", skip, true);
      removeEventListener("pointerdown", skip, true);
    };
    const skip = () => finish(220);
    timers.push(setTimeout(() => finish(END_MS - HOLD_MS), left));
    addEventListener("keydown", skip, true);
    addEventListener("pointerdown", skip, true);
    return () => {
      timers.forEach(clearTimeout);
      removeEventListener("keydown", skip, true);
      removeEventListener("pointerdown", skip, true);
      booting = false;
    };
  }, []);

  const on = phase !== "off";
  const now = useNow(1000);
  const bot = useQuery({ queryKey: ["bot-status"], queryFn: api.botStatus, enabled: on, retry: false, refetchInterval: false });
  const agent = useQuery({ queryKey: ["agent-state"], queryFn: () => get<AgentState>("/agent/state"), enabled: on, retry: false, refetchInterval: false });
  if (!on) return null;

  const B = bot.data;
  const A = agent.data;
  const offline = bot.isError && agent.isError;
  const wait = (q: { isPending: boolean }) => (q.isPending ? "…" : "—");
  const sess = marketSession(now);
  const modes = A?.modes ? Object.entries(A.modes).filter(([, m]) => m !== "auto") : [];
  const rows: [string, string, Tone][] = [
    ["LINK", offline ? "OFFLINE · API UNREACHABLE" : B || A ? "ONLINE · LOCAL API" : "…", offline ? "alert" : B || A ? "ink" : "dim"],
    [
      "BOT",
      !B
        ? wait(bot)
        : B.active === false
          ? B.routines_enabled === false
            ? "OFF · ROUTINES DISABLED"
            : "STALE · NO RECENT ROUTINE"
          : B.last_llm_run
            ? `ACTIVE · ${B.last_llm_run.routine.toUpperCase()} ${now ? fmtAge(B.last_llm_run.started_at, now) : ""}`
            : "ACTIVE",
      !B ? "dim" : B.active === false ? "alert" : "cyan",
    ],
    [
      "AGENT",
      !A
        ? wait(agent)
        : `${A.paused ? "PAUSED" : modes.length ? `APPROVE · ${modes.map(([r]) => r.toUpperCase()).join(" ")}` : "AUTO"}${A.pending ? ` · ${A.pending} PENDING` : ""}`,
      !A ? "dim" : A.pending ? "alert" : A.paused ? "warn" : "cyan",
    ],
    ["SESSION", now ? `${sess.label.toUpperCase()}${sess.detail ? ` · ${sess.detail}` : ""}` : "…", "ink"],
    ["BOOK", B?.dry_run ? "PAPER · DRY RUN" : "PAPER", "ink"],
  ];

  return (
    <div className={`mx-boot${phase === "out" ? " out" : ""}`} role="status" aria-label="Terminal starting">
      <div className="mx-boot-scan" />
      <div className="mx-boot-card">
        <svg className="mx-boot-mark" viewBox="0 0 64 64" aria-hidden="true">
          <path pathLength={1} d="M32 4 56 18 56 46 32 60 8 46 8 18Z" />
          <path pathLength={1} d="M40 24 33 20 24 25 24 39 33 44 40 40" />
          <path pathLength={1} className="tick" d="M28 36 33 31 36 33 44 25" />
        </svg>
        <div className="mx-boot-word">
          CROMAZ<span>TERMINAL</span>
        </div>
        <div className="mx-boot-lines">
          {rows.map(([k, v, t], i) => (
            <div key={k} className="mx-boot-line" style={{ "--i": i } as CSSProperties}>
              <span className="k">{k}</span>
              <span className="lead" />
              <span className={`v ${t}`}>{v}</span>
            </div>
          ))}
        </div>
        <div className="mx-boot-skip">any key to skip</div>
      </div>
    </div>
  );
}
