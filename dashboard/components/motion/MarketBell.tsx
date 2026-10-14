"use client";

/**
 * Market bells — at 09:30:00 and 16:00:00 ET on weekdays: a ~2.4 s title
 * card (MARKET OPEN / MARKET CLOSED, the session date, a sweeping amber rule)
 * and `window` CustomEvent("cromaz:bell", {detail:{kind}}) for the sound
 * engine. The event fires at any motion level; the card is skipped when
 * motion is off. Holidays are not modelled (same as marketSession).
 * Dev hook: window.__cromazBell("open" | "close").
 */
import { useEffect, useState } from "react";
import { motionNow } from "./settings";

type Kind = "open" | "close";

declare global {
  interface Window {
    __cromazBell?: (kind?: Kind) => void;
  }
}

const NY = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
const NY_DATE = new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", weekday: "short", day: "2-digit", month: "short", year: "numeric" });
const BELLS: [Kind, number][] = [
  ["open", 9 * 3600 + 30 * 60],
  ["close", 16 * 3600],
];
const CARD_MS = 2400;

function nyClock(ms: number) {
  const p = Object.fromEntries(NY.formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  return { wd: p.weekday, secs: +p.hour * 3600 + +p.minute * 60 + +p.second };
}

export function MarketBell() {
  const [card, setCard] = useState<{ kind: Kind; at: number } | null>(null);

  useEffect(() => {
    let hide: ReturnType<typeof setTimeout> | undefined;
    const fire = (kind: Kind) => {
      window.dispatchEvent(new CustomEvent("cromaz:bell", { detail: { kind } }));
      if (motionNow() === "off") return;
      clearTimeout(hide);
      setCard({ kind, at: Date.now() });
      hide = setTimeout(() => setCard(null), CARD_MS);
    };
    let prev = nyClock(Date.now());
    // 1 s poll; a throttled background tab still catches the crossing, and a
    // crossing older than 90 s (laptop asleep through the bell) is dropped.
    const iv = setInterval(() => {
      const cur = nyClock(Date.now());
      if (cur.wd !== "Sat" && cur.wd !== "Sun")
        for (const [kind, at] of BELLS) if (prev.secs < at && cur.secs >= at && cur.secs - at < 90) fire(kind);
      prev = cur;
    }, 1000);
    window.__cromazBell = (kind = "open") => fire(kind === "close" ? "close" : "open");
    return () => {
      clearInterval(iv);
      clearTimeout(hide);
      delete window.__cromazBell;
    };
  }, []);

  if (!card) return null;
  const open = card.kind === "open";
  return (
    <div key={card.at} className={`mx-bell ${card.kind}`} role="status" aria-live="polite">
      <div className="mx-bell-band">
        <div className="mx-bell-k">NYSE · {NY_DATE.format(new Date(card.at)).toUpperCase().replace(/,/g, "")}</div>
        <div className="mx-bell-t">{open ? "MARKET OPEN" : "MARKET CLOSED"}</div>
        <div className="mx-bell-rule" />
        <div className="mx-bell-s">{open ? "09:30:00 ET · regular session until 16:00" : "16:00:00 ET · after-hours until 20:00"}</div>
      </div>
    </div>
  );
}
