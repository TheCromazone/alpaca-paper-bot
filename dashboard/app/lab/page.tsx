"use client";

import { ReplayPanel } from "@/components/lab/ReplayPanel";
import { BacktestPanel } from "@/components/lab/BacktestPanel";
import { SleevesPanel } from "@/components/lab/SleevesPanel";

/**
 * LAB — research: replay any past LLM routine step by step (RPLY), test a
 * strategy on daily history before trusting it (BTST), and see each actor's
 * sub-account inside the one paper account (SLV).
 */
const ROW1 = "max(520px, calc((100vh - 108px) * 0.66))";
const ROW2 = "max(600px, calc(100vh - 140px))";

export default function LabPage() {
  return (
    <div style={{ display: "grid", gap: "var(--gap)" }}>
      <div className="lp">
        <ReplayPanel className="span-12" style={{ height: ROW1 }} />
      </div>
      <div className="lp">
        <BacktestPanel className="span-7" style={{ height: ROW2 }} />
        <SleevesPanel className="span-5" style={{ height: ROW2 }} />
      </div>
    </div>
  );
}
