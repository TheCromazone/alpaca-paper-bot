"use client";

/**
 * AGNT — the agent's control room. First viewport (1440×900) holds it all:
 * [CTRL kill switch + modes | QUEUE approvals with what-ifs | ACTV ledger]
 * over [ALRT alerts & Loops | LOG rule fires].
 */
import { ControlPanel } from "@/components/agent/Control";
import { QueuePanel } from "@/components/agent/Queue";
import { ActivityPanel } from "@/components/agent/Activity";
import { RuleLogPanel, RulesPanel } from "@/components/agent/Rules";

// Chrome (66) + status bar (24) + main padding (12) + one row gap (6) = 108px;
// the two rows split the rest 56/44 so the whole screen fits at 1440×900.
const FREE = "(100vh - 108px)";
const ROW1 = `max(420px, calc(${FREE} * 0.56))`;
const ROW2 = `max(300px, calc(${FREE} * 0.44 - 1px))`;

export default function AgentPage() {
  return (
    <div style={{ display: "grid", gap: "var(--gap)" }}>
      <div className="lp">
        <ControlPanel className="span-3" style={{ height: ROW1 }} />
        <QueuePanel className="span-5" style={{ height: ROW1 }} />
        <ActivityPanel className="span-4" style={{ height: ROW1 }} />
      </div>
      <div className="lp">
        <RulesPanel className="span-8" style={{ height: ROW2 }} />
        <RuleLogPanel className="span-4" style={{ height: ROW2 }} />
      </div>
    </div>
  );
}
