import { useSyncExternalStore } from "react";

/**
 * Wall-clock as React state: one shared 1 s ticker, read via
 * useSyncExternalStore so render stays pure (no Date.now() in render — the
 * React Compiler lint forbids it) and SSR/hydration paint the same thing.
 * Returns 0 on the server and during hydration; treat 0 as "not yet".
 */
let now = 0;
let timer: ReturnType<typeof setInterval> | null = null;
const subs = new Set<() => void>();

function subscribe(cb: () => void) {
  subs.add(cb);
  if (timer == null) {
    now = Date.now();
    timer = setInterval(() => {
      now = Date.now();
      subs.forEach((s) => s());
    }, 1000);
  }
  return () => {
    subs.delete(cb);
    if (subs.size === 0 && timer != null) {
      clearInterval(timer);
      timer = null;
    }
  };
}

export function useNow(): number {
  return useSyncExternalStore(subscribe, () => now, () => 0);
}
