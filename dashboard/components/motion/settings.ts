"use client";

/**
 * Motion setting + shared one-shot animation helpers for the cinematic layer.
 *
 * localStorage["cromaz_motion"] = full | calm | off (default full); the OS
 * `prefers-reduced-motion: reduce` forces "off". Every JS animation asks
 * `canAnimate()` first, so the setting gates JS as well as CSS
 * (html[data-motion] drives the CSS side). Contract: design/TERMINAL.md "Motion".
 *
 *   full  everything: ambient backdrop, pulses, boot, entrances, data cues
 *   calm  no ambient/looping motion, no boot or entrances; data cues stay
 *         (tick flash, rolling digits, header sweep, chart draw-on, bells)
 *   off   nothing moves
 */
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from "react";

export type Motion = "full" | "calm" | "off";

const KEY = "cromaz_motion";
const EVT = "cromaz:motion";
const RM = "(prefers-reduced-motion: reduce)";

// JS mirrors of the CSS tokens in globals.css ("Cinematic layer").
export const EASE_OUT_EXPO = "cubic-bezier(0.16, 1, 0.3, 1)";
export const DUR_DRAW = 900;

function stored(): Motion {
  try {
    const v = localStorage.getItem(KEY);
    return v === "calm" || v === "off" ? v : "full";
  } catch {
    return "full";
  }
}

const reduced = () => typeof matchMedia === "function" && matchMedia(RM).matches;

/** Effective level right now (non-hook, for event handlers and effects). */
export function motionNow(): Motion {
  if (typeof window === "undefined") return "off";
  return reduced() ? "off" : stored();
}

/** One-shot animations run only when the level allows it AND the page is
 *  visible — a hidden document never ends up with content parked mid-animation. */
export function canAnimate(min: "full" | "calm" = "full"): boolean {
  if (typeof document === "undefined" || document.visibilityState !== "visible") return false;
  const m = motionNow();
  return m === "full" || (min === "calm" && m === "calm");
}

function subscribe(cb: () => void) {
  const mq = matchMedia(RM);
  window.addEventListener("storage", cb);
  window.addEventListener(EVT, cb);
  mq.addEventListener("change", cb);
  return () => {
    window.removeEventListener("storage", cb);
    window.removeEventListener(EVT, cb);
    mq.removeEventListener("change", cb);
  };
}

export function setMotion(m: Motion) {
  try {
    localStorage.setItem(KEY, m);
  } catch {
    /* private mode: the in-tab event still flips this tab */
  }
  window.dispatchEvent(new Event(EVT));
}

/** The user's stored choice (what the toggle shows). */
export function useMotionSetting(): Motion {
  return useSyncExternalStore(subscribe, stored, () => "full");
}

/** Effective level; live across components and tabs. Mirrors it onto
 *  <html data-motion> for the CSS gates. "off" on the server / hydration. */
export function useMotion(): Motion {
  const m = useSyncExternalStore(subscribe, motionNow, () => "off" as Motion);
  useEffect(() => {
    document.documentElement.dataset.motion = m;
  }, [m]);
  return m;
}

// ── panel entrance ───────────────────────────────────────────────────────

let enterTimer: ReturnType<typeof setTimeout> | undefined;

/** Arms the one-time panel entrance (CSS on html[data-enter]) for 1.7 s —
 *  long enough for the deepest stagger to finish, then the attribute goes
 *  and every panel is in its normal, static state. */
export function playEntrance() {
  if (!canAnimate("full")) return;
  const html = document.documentElement;
  clearTimeout(enterTimer);
  delete html.dataset.enter;
  void html.offsetWidth; // restart the CSS animation on a re-arm
  html.dataset.enter = "1";
  enterTimer = setTimeout(() => delete html.dataset.enter, 1700);
}

// ── draw-on reveal ───────────────────────────────────────────────────────

/**
 * Left→right wipe (clip-path) on the returned ref whenever `key` changes to a
 * non-null value. Time series run left→right, so the wipe reads as the line
 * drawing itself. WAAPI with no fill: when it ends (or never runs) the element
 * is in its normal, fully visible state. Runs before paint, so no flash of
 * the finished line.
 */
export function useReveal<T extends Element>(key: string | null, duration = DUR_DRAW) {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !key || !canAnimate("calm")) return;
    const a = el.animate([{ clipPath: "inset(-4px 100% -4px -4px)" }, { clipPath: "inset(-4px -4px -4px -4px)" }], {
      duration,
      easing: EASE_OUT_EXPO,
    });
    return () => a.cancel();
  }, [key, duration]);
  return ref;
}
