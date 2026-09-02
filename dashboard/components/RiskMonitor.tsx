"use client";

import { useQuery } from "@tanstack/react-query";
import { api, PortfolioSummary, RiskLimits } from "@/lib/api";

type Level = "clear" | "watch" | "breach";

type Guardrail = {
  label: string;
  value: string;
  policy: string;
  utilization: number;
  level: Level;
};

function pct(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

function upperBoundLevel(value: number, limit: number): Level {
  if (value > limit) return "breach";
  if (value >= limit * 0.85) return "watch";
  return "clear";
}

function lowerBoundLevel(value: number, floor: number): Level {
  if (value < floor) return "breach";
  if (value < floor + 0.05) return "watch";
  return "clear";
}

export function RiskMonitor({ summary }: { summary?: PortfolioSummary }) {
  const { data: limits } = useQuery<RiskLimits>({
    queryKey: ["risk-limits"],
    queryFn: api.riskLimits,
    staleTime: Infinity,
  });

  if (!summary || !limits || summary.equity <= 0) return null;

  const grossExposure = Math.max(0, summary.invested / summary.equity);
  const cashReserve = summary.cash / summary.equity;
  const largestSector = summary.sector_breakdown[0];
  const largestSectorWeight = largestSector?.weight ?? 0;
  const positionUtilization = summary.position_count / limits.max_positions;

  const guardrails: Guardrail[] = [
    {
      label: "Gross exposure",
      value: pct(grossExposure),
      policy: `cap ${pct(limits.max_gross_exposure_pct)}`,
      utilization: grossExposure / limits.max_gross_exposure_pct,
      level: upperBoundLevel(grossExposure, limits.max_gross_exposure_pct),
    },
    {
      label: "Cash reserve",
      value: pct(cashReserve),
      policy: `floor ${pct(limits.min_cash_reserve_pct)}`,
      utilization: limits.min_cash_reserve_pct / Math.max(cashReserve, 0.001),
      level: lowerBoundLevel(cashReserve, limits.min_cash_reserve_pct),
    },
    {
      label: largestSector ? `${largestSector.sector} sleeve` : "Largest sleeve",
      value: pct(largestSectorWeight),
      policy: `cap ${pct(limits.max_sector_exposure_pct)}`,
      utilization: largestSectorWeight / limits.max_sector_exposure_pct,
      level: upperBoundLevel(largestSectorWeight, limits.max_sector_exposure_pct),
    },
    {
      label: "Open names",
      value: `${summary.position_count} / ${limits.max_positions}`,
      policy: `entry cap ${pct(limits.max_position_pct)}`,
      utilization: positionUtilization,
      level: upperBoundLevel(summary.position_count, limits.max_positions),
    },
  ];

  const breaches = guardrails.filter((item) => item.level === "breach").length;
  const watches = guardrails.filter((item) => item.level === "watch").length;
  const overall: Level = breaches ? "breach" : watches ? "watch" : "clear";

  return (
    <section className="risk-monitor" aria-label="Portfolio risk guardrails">
      <div className="risk-monitor-head">
        <div>
          <div className="mono smallcaps risk-kicker">Risk envelope</div>
          <div className="display risk-title">Pre-trade guardrails</div>
        </div>
        <div className={`mono smallcaps risk-state ${overall}`}>
          <span aria-hidden="true" className="risk-state-dot" />
          {overall === "clear"
            ? "all clear"
            : overall === "watch"
              ? `${watches} near limit`
              : `${breaches} blocked`}
        </div>
      </div>

      <div className="risk-grid">
        {guardrails.map((item) => (
          <div className={`risk-cell ${item.level}`} key={item.label}>
            <div className="mono smallcaps risk-label">{item.label}</div>
            <div className="display mono tabular-nums risk-value">{item.value}</div>
            <div className="risk-meter" aria-hidden="true">
              <span style={{ width: `${Math.min(100, item.utilization * 100)}%` }} />
            </div>
            <div className="mono smallcaps risk-policy">{item.policy}</div>
          </div>
        ))}
      </div>
    </section>
  );
}
