"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Appetite, AppetiteLevel } from "@/lib/api";

const STOPS: { level: AppetiteLevel; name: string }[] = [
  { level: -2, name: "Defensive" },
  { level: -1, name: "Cautious" },
  { level: 0, name: "Neutral" },
  { level: 1, name: "Assertive" },
  { level: 2, name: "Aggressive" },
];

function tone(level: AppetiteLevel): string {
  if (level <= -1) return "calm";
  if (level === 0) return "even";
  if (level === 1) return "warm";
  return "hot";
}

/**
 * The bot throttle — a segmented 5-stop control steering how much risk the
 * LLM routines may take (fear ⟷ greed, Stocktwits-sentiment-index style).
 * Not a suggestion box: the level lands in bot_settings and place_buy
 * re-reads it per order, scaling the per-buy cap (2.5%–8%), fresh names/day
 * (1–4), the auto trailing stop (7%–14%) and the midday cut (−5%…−10%).
 * Hard caps (gross exposure, cash floor, sector, position count) never move.
 */
export function AppetiteDial() {
  const qc = useQueryClient();
  const { data } = useQuery<Appetite>({
    queryKey: ["appetite"],
    queryFn: api.appetite,
  });
  const mutation = useMutation({
    mutationFn: api.setAppetite,
    onSuccess: (fresh) => qc.setQueryData(["appetite"], fresh),
  });

  // Optimistic: show the level being written while the POST is in flight.
  const level = (
    mutation.isPending && mutation.variables !== undefined
      ? mutation.variables
      : (data?.level ?? 0)
  ) as AppetiteLevel;
  const activeIdx = level + 2;
  const stop = STOPS[activeIdx];
  const eff = data?.effective;

  const set = (next: AppetiteLevel) => {
    if (next !== level) mutation.mutate(next);
  };

  const caps = eff
    ? [
        {
          label: "Per buy",
          value: `${(eff.max_position_pct * 100).toFixed(1)}%`,
          policy: "of equity, cap",
        },
        {
          label: "Fresh names",
          value: `${eff.max_new_per_day}`,
          policy: "per day, cap",
        },
        {
          label: "Trailing stop",
          value: `${(eff.trailing_stop_pct * 100).toFixed(0)}%`,
          policy: "auto-attached",
        },
        {
          label: "Cut line",
          value: `−${(eff.midday_cut_pct * 100).toFixed(0)}%`,
          policy: "midday exit",
        },
      ]
    : [];

  return (
    <section
      className={`appetite ${tone(level)}`}
      aria-label="Bot risk appetite throttle"
    >
      <div className="risk-monitor-head">
        <div>
          <div className="mono smallcaps risk-kicker">Bot throttle</div>
          <div className="display risk-title">Risk appetite</div>
        </div>
        <div className="mono smallcaps appetite-state">
          <span aria-hidden="true" className="risk-state-dot" />
          {stop.name}
          {mutation.isPending ? " …" : ""}
        </div>
      </div>

      <div className="appetite-seg" role="radiogroup" aria-label="Risk appetite level">
        <span
          aria-hidden="true"
          className="appetite-thumb"
          style={{ transform: `translateX(${activeIdx * 100}%)` }}
        />
        {STOPS.map((s) => (
          <button
            key={s.level}
            type="button"
            role="radio"
            aria-checked={s.level === level}
            className={`appetite-seg-btn${s.level === level ? " active" : ""}`}
            onClick={() => set(s.level)}
          >
            <span className="mono appetite-seg-level">
              {s.level > 0 ? `+${s.level}` : s.level === 0 ? "0" : `−${-s.level}`}
            </span>
            <span className="mono smallcaps appetite-seg-name">{s.name}</span>
          </button>
        ))}
      </div>
      <div className="appetite-spectrum" aria-hidden="true">
        <span className="mono smallcaps">capital preservation</span>
        <span className="appetite-spectrum-rule" />
        <span className="mono smallcaps">max participation</span>
      </div>

      {caps.length ? (
        <div className="risk-grid appetite-caps">
          {caps.map((c) => (
            <div className="risk-cell" key={c.label}>
              <div className="mono smallcaps risk-label">{c.label}</div>
              <div className="display mono tabular-nums risk-value">{c.value}</div>
              <div className="mono smallcaps risk-policy">{c.policy}</div>
            </div>
          ))}
        </div>
      ) : null}

      {data?.stance ? (
        <div className="appetite-stance">
          <span aria-hidden="true" className="appetite-stance-tick" />
          {data.stance}
        </div>
      ) : null}
      {mutation.isError ? (
        <div className="mono smallcaps appetite-error">
          {(mutation.error as Error).message}
        </div>
      ) : null}
    </section>
  );
}
