"use client";

import { setMotion, useMotion, useMotionSetting, type Motion } from "./settings";

const NEXT: Record<Motion, Motion> = { full: "calm", calm: "off", off: "full" };
const LIT: Record<Motion, number> = { full: 3, calm: 2, off: 0 };

/** TopBar control: cycles FULL → CALM → OFF. Three amber ticks = level. */
export function MotionToggle() {
  const pref = useMotionSetting();
  const eff = useMotion();
  const forced = eff === "off" && pref !== "off"; // OS reduced-motion wins
  const lit = forced ? 0 : LIT[pref];
  return (
    <button
      type="button"
      className="mx-toggle"
      onClick={() => setMotion(NEXT[pref])}
      title={
        forced
          ? "Motion is off: the OS asks for reduced motion"
          : `Motion ${pref.toUpperCase()} — click for ${NEXT[pref].toUpperCase()}. FULL: ambient backdrop, boot, pulses. CALM: data cues only. OFF: nothing moves.`
      }
      aria-label={`Motion ${pref}${forced ? " (reduced by system)" : ""}; switch to ${NEXT[pref]}`}
    >
      <span className="mx-toggle-bars" aria-hidden="true">
        {[0, 1, 2].map((i) => (
          <i key={i} data-on={i < lit ? "1" : undefined} />
        ))}
      </span>
      <span className="mx-toggle-v">{forced ? "OS" : pref.toUpperCase()}</span>
    </button>
  );
}
