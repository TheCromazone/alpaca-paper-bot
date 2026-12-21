"use client";

import { useQuery } from "@tanstack/react-query";
import { api, type Appetite } from "@/lib/api";

/** The bot's live, dial-scaled caps — GET /bot/appetite, the same profile
 *  place_buy and the midday prompt read. Neutral-dial defaults until it loads,
 *  so copy never claims a number the bot isn't trading. */
export function useCaps() {
  const { data } = useQuery<Appetite>({ queryKey: ["appetite"], queryFn: api.appetite, staleTime: 60_000 });
  // Fixed (not dial-scaled) earnings buy blackout, from GET /risk/limits.
  const { data: limits } = useQuery({ queryKey: ["risk-limits"], queryFn: api.riskLimits, staleTime: 300_000, refetchInterval: false, retry: false });
  const e = data?.effective;
  return {
    blackout: limits?.earnings_blackout_days ?? 7,
    pos: e?.max_position_pct ?? 0.05,
    names: e?.max_new_per_day ?? 2,
    trail: e?.trailing_stop_pct ?? 0.1,
    cut: e?.midday_cut_pct ?? 0.07,
  };
}
