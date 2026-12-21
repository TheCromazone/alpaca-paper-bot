"use client";

import { DigestPanel } from "@/components/intel/DigestPanel";
import { DriftPanel } from "@/components/intel/DriftPanel";
import { TimelinePanel } from "@/components/intel/TimelinePanel";
import { AttributionPanel } from "@/components/intel/AttributionPanel";
import { ScreenerPanel } from "@/components/intel/ScreenerPanel";

/**
 * INTL — intelligence: what happened (digest), what's off-strategy (drift),
 * what's coming (event timeline), why the book returned what it did
 * (attribution), and where to look next (screen).
 */
// First viewport at 1440×900: chrome + status + padding ≈ 102px, two row gaps
// 12px; DGST|DRFT take ~42% of the rest and EVTS ~36%, so both rows and the
// head of ATTR|EQS are on screen. ATTR|EQS get a full working height below.
const FREE = "(100vh - 114px)";
const ROW1 = `max(290px, calc(${FREE} * 0.42))`;
const ROW2 = `max(250px, calc(${FREE} * 0.36))`;
const ROW3 = `max(540px, calc(100vh - 140px))`;

export default function IntelPage() {
  return (
    <div style={{ display: "grid", gap: "var(--gap)" }}>
      <div className="lp">
        <DigestPanel className="span-7" style={{ height: ROW1 }} />
        <DriftPanel className="span-5" style={{ height: ROW1 }} />
      </div>
      <div className="lp">
        <TimelinePanel className="span-12" style={{ height: ROW2 }} />
      </div>
      <div className="lp">
        <AttributionPanel className="span-6" style={{ height: ROW3 }} />
        <ScreenerPanel className="span-6" style={{ height: ROW3 }} />
      </div>
    </div>
  );
}
