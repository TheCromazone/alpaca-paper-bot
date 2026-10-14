"use client";

/**
 * CTRL — the agent's control surface: the kill switch with who/when, the
 * AUTO / APPROVE mode of each order window, and the alert channels.
 */
import type { CSSProperties } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agent, type AgentState, type ApprovalMode, type QueueRoutine } from "@/lib/api";
import { Panel, Seg, useNow } from "@/components/term/ui";
import { etHM, dayOf } from "@/components/term/feedKit";
import { NotifySoundControls, PauseSwitch } from "./Chrome";
import { invalidateAgent, srcLabel, useAgentState } from "./shared";
import css from "./agent.module.css";

const WINDOWS: { routine: QueueRoutine; at: string; what: string; auto: string; approve: string }[] = [
  {
    routine: "execute",
    at: "09:30",
    what: "the only buy window",
    auto: "Buys submit on their own, inside every cap.",
    approve: "Buys wait in QUEUE for your tap; unapproved ones expire at 16:00 ET.",
  },
  {
    routine: "midday",
    at: "13:00",
    what: "the only sell window",
    auto: "Cuts and trims submit on their own.",
    approve: "Sells wait in QUEUE. The 5-min protective stop still sells breaches on its own.",
  },
];

export function ControlPanel({ className = "", style }: { className?: string; style?: CSSProperties }) {
  const qc = useQueryClient();
  const { data: st, isError } = useAgentState();
  // Who flipped the switch last, and why.
  const { data: last } = useQuery({
    queryKey: ["agent-events", "ctrl"],
    queryFn: () => agent.agentEvents(0, 1, ["pause", "resume"]),
    refetchInterval: 60_000,
    retry: false,
  });
  const ev = last?.events[0];
  const mode = useMutation({
    mutationFn: (v: { routine: QueueRoutine; mode: ApprovalMode }) => agent.setMode(v.routine, v.mode),
    onSuccess: (s) => {
      qc.setQueryData<AgentState>(["agent-state"], (old) => (old ? { ...old, ...s } : old));
      invalidateAgent(qc);
    },
  });
  const paused = !!st?.paused;
  const now = useNow(60_000);
  const today = now ? dayOf(new Date(now).toISOString()) : "";

  return (
    <Panel
      code="CTRL"
      title="Agent control"
      sub={st ? (paused ? <span className="pill alert">Paused</span> : <span className="pill cyan">Live</span>) : undefined}
      className={className}
      style={style}
      bodyStyle={{ overflow: "auto" }}
      testId="panel-ctrl"
    >
      {isError && !st ? (
        <div className={css.note} style={{ color: "var(--alert)" }}>
          /agent/state did not respond — controls are disabled until the API is back.
        </div>
      ) : null}
      <PauseSwitch big />
      <div className={css.ctrlState}>
        {paused ? (
          <span>
            <b style={{ color: "var(--alert)" }}>No autonomous orders.</b> Routines and Loops are blocked; they log what they would have done.
          </span>
        ) : (
          <span>
            <b style={{ color: "var(--ink)" }}>Live.</b> Routines and Loops may place orders inside the caps.
          </span>
        )}
        {ev && (
          <span className={css.ctrlWho}>
            {ev.kind === "pause" ? "Paused" : "Resumed"} by {srcLabel(ev.source)} · {dayOf(ev.at) === today ? "" : `${dayOf(ev.at).slice(5)} `}
            {etHM(ev.at)} ET{ev.detail ? ` · ${ev.detail}` : ""}
          </span>
        )}
        <span className={css.ctrlWho} title="PAUSE stops every autonomous broker mutation and nothing else">
          Never blocked: your Desk &amp; ticket trades, approving a proposal, the 5-min protective stop.
        </span>
      </div>

      <div className={css.secHead}>Order windows</div>
      {WINDOWS.map((w) => {
        const m = st?.modes[w.routine] ?? "auto";
        return (
          <div key={w.routine} className={css.window} data-testid={`mode-${w.routine}`}>
            <div className={css.windowTop}>
              <span className={css.routine}>{w.routine}</span>
              <span className={css.at}>{w.at} ET</span>
              <span className={css.what}>{w.what}</span>
              <Seg<ApprovalMode>
                label={`${w.routine} approval mode`}
                options={[
                  { value: "auto", label: "AUTO" },
                  { value: "approve", label: "APPROVE" },
                ]}
                value={mode.isPending && mode.variables?.routine === w.routine ? mode.variables.mode : m}
                onChange={(v) => st && v !== m && mode.mutate({ routine: w.routine, mode: v })}
              />
            </div>
            <div className={css.consequence}>{m === "approve" ? w.approve : w.auto}</div>
          </div>
        );
      })}
      {mode.isError && <div className={css.note} style={{ color: "var(--alert)" }}>{(mode.error as Error).message}</div>}

      <div className={css.secHead}>Alert channels</div>
      <NotifySoundControls dense />
    </Panel>
  );
}
