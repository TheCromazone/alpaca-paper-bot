"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Appetite, AppetiteLevel } from "@/lib/api";
import { Panel, Seg } from "@/components/term/ui";

const STOPS = [
  { value: "-2", label: "−2 DEF" },
  { value: "-1", label: "−1 CAU" },
  { value: "0", label: "0 NEU" },
  { value: "1", label: "+1 ASR" },
  { value: "2", label: "+2 AGG" },
] as const;
type Stop = (typeof STOPS)[number]["value"];

/**
 * The bot throttle. Not a suggestion box: the level lands in bot_settings and
 * place_buy re-reads it per order, scaling the per-buy cap (2.5%–8%), fresh
 * names/day (1–4), the auto trailing stop (7%–14%) and the midday cut
 * (−5%…−10%). Hard caps (gross exposure, cash floor, sector, position count)
 * never move. Writes invalidate every query so the terminal's guard math and
 * copy (useCaps) follow the new level at once.
 */
export function AppetiteDial({ className = "", style }: { className?: string; style?: React.CSSProperties }) {
  const qc = useQueryClient();
  const { data } = useQuery<Appetite>({ queryKey: ["appetite"], queryFn: api.appetite });
  const mutation = useMutation({
    mutationFn: api.setAppetite,
    onSuccess: (fresh) => {
      qc.setQueryData(["appetite"], fresh);
      qc.invalidateQueries();
    },
  });

  // Optimistic: show the level being written while the POST is in flight.
  const level = (mutation.isPending && mutation.variables !== undefined ? mutation.variables : (data?.level ?? 0)) as AppetiteLevel;
  const eff = data?.effective;
  const caps = eff
    ? [
        ["Per buy", `${(eff.max_position_pct * 100).toFixed(1)}%`, "of equity"],
        ["Fresh names", `${eff.max_new_per_day}`, "per day"],
        ["Trail stop", `${(eff.trailing_stop_pct * 100).toFixed(0)}%`, "auto-attached"],
        ["Midday cut", `−${(eff.midday_cut_pct * 100).toFixed(0)}%`, "from cost"],
        ["Pick budget", `${(eff.picks_max_pct * 100).toFixed(0)}%`, "of equity, all picks"],
      ]
    : [];

  return (
    <Panel
      code="DIAL"
      title="Risk appetite"
      sub={data ? `${data.label}${mutation.isPending ? " …" : ""}` : undefined}
      className={className}
      style={style}
      testId="appetite-dial"
    >
      <div style={{ display: "grid", gap: 8 }}>
        <Seg<Stop>
          label="Risk appetite level"
          options={STOPS as unknown as { value: Stop; label: string }[]}
          value={String(level) as Stop}
          onChange={(v) => Number(v) !== level && mutation.mutate(Number(v) as AppetiteLevel)}
        />
        {caps.length > 0 && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 6 }}>
            {caps.map(([k, v, sub]) => (
              <div className="kpi" key={k}>
                <div className="kpi-label">{k}</div>
                <div className="kpi-value num">{v}</div>
                <div className="kpi-sub">{sub}</div>
              </div>
            ))}
          </div>
        )}
        {data?.stance && <div className="dim" style={{ fontSize: 11, lineHeight: 1.4 }}>{data.stance}</div>}
        {mutation.isError && <div className="down" style={{ fontSize: 11 }}>{(mutation.error as Error).message}</div>}
      </div>
    </Panel>
  );
}
