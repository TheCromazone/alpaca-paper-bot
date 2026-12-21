"use client";

/**
 * Cinematic motion layer, mounted once in app/layout.tsx beside `.term`:
 * ambient WebGL backdrop (z −1, behind everything), session + P&L auras,
 * agent-event edge glows, market-bell title cards and the once-per-session
 * boot. Owns html[data-motion]; arms the panel entrance on every route.
 * Contract: design/TERMINAL.md "Motion".
 */
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { Aura } from "./Aura";
import { Backdrop } from "./Backdrop";
import { BootSequence, isBooting } from "./BootSequence";
import { EventGlow } from "./EventGlow";
import { MarketBell } from "./MarketBell";
import { playEntrance, useMotion } from "./settings";

export function MotionLayer() {
  const motion = useMotion();
  const pathname = usePathname();

  // Panels assemble on each page; on the first load the boot does it as it lifts.
  useEffect(() => {
    if (!isBooting()) playEntrance();
  }, [pathname]);

  return (
    <>
      <Backdrop motion={motion} />
      <Aura />
      <EventGlow />
      <MarketBell />
      <BootSequence />
    </>
  );
}
