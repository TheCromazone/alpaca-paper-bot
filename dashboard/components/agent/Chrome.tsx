"use client";

/**
 * Agent controls that live in the terminal chrome: the PAUSE kill switch
 * (press-and-hold to arm, one click to resume), the pending-approvals chip,
 * and the settings popover (notifications, sound, motion). The CTRL panel
 * reuses the switch (`big`) and the notify/sound controls.
 */
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { agent, type AgentControl, type AgentState } from "@/lib/api";
import { MotionToggle } from "@/components/motion/MotionToggle";
import { notifyEvent } from "./AgentLayer";
import { playCue, unlockAudio } from "./sound";
import { NOTIFY_KEY, SOUND_KEY, enableNotifications, invalidateAgent, setPref, useAgentState, useNotifyPermission, usePref } from "./shared";
import css from "./agent.module.css";

export const HOLD_MS = 700;

export function usePauseMutation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (paused: boolean) => agent.setPause(paused, paused ? "kill switch · dashboard" : ""),
    onSuccess: (st: AgentControl) => {
      qc.setQueryData<AgentState>(["agent-state"], (old) => (old ? { ...old, ...st } : old));
      invalidateAgent(qc);
    },
  });
}

/**
 * The kill switch. Arming needs a ~700 ms press-and-hold (pointer, or holding
 * Enter/Space) — a stray click can't stop the bot; letting go early cancels.
 * Resuming is one click. PAUSE blocks routines and Loops only: the user's own
 * Desk/ticket trades, approvals and the protective 5-min stop still run.
 */
export function PauseSwitch({ big = false }: { big?: boolean }) {
  const { data, isError } = useAgentState();
  const mut = usePauseMutation();
  const [holding, setHolding] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Resume only on a press that STARTED on the resume button: releasing the
  // hold that just paused (pointerup → click, Space keyup, Enter auto-repeat)
  // must never resume in the same gesture.
  const resumeArmed = useRef(false);
  const paused = !!data?.paused;

  const cancel = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setHolding(false);
  };
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);
  const start = () => {
    if (paused || mut.isPending || timer.current || !data) return;
    resumeArmed.current = false;
    setHolding(true);
    timer.current = setTimeout(() => {
      timer.current = null;
      setHolding(false);
      mut.mutate(true);
    }, HOLD_MS);
  };

  const err = mut.isError ? (mut.error as Error).message : null;
  if (paused) {
    return (
      <button
        type="button"
        className={`${css.pause} ${css.paused}${big ? ` ${css.big}` : ""}`}
        onPointerDown={() => {
          resumeArmed.current = true;
        }}
        onKeyDown={(e) => {
          if (!e.repeat && (e.key === "Enter" || e.key === " ")) resumeArmed.current = true;
        }}
        onClick={() => {
          if (!resumeArmed.current) return;
          resumeArmed.current = false;
          mut.mutate(false);
        }}
        disabled={mut.isPending}
        data-testid={big ? "pause-switch-big" : "pause-switch"}
        data-paused="true"
        title="Agent PAUSED — routines and Loops place no orders. Click to resume."
      >
        <span className={css.pauseGlyph} aria-hidden="true">❚❚</span>
        <span>{mut.isPending ? "Resuming…" : big ? "Paused · click to resume" : "Paused · resume"}</span>
      </button>
    );
  }
  return (
    <button
      type="button"
      className={`${css.pause}${big ? ` ${css.big}` : ""}`}
      data-holding={holding || undefined}
      data-testid={big ? "pause-switch-big" : "pause-switch"}
      data-paused="false"
      disabled={!data || mut.isPending}
      aria-label="Pause the agent — press and hold"
      title={
        err
          ? `Pause failed: ${err}`
          : isError || !data
            ? "Agent API unavailable"
            : "Kill switch — press and hold to stop routines and Loops from placing orders. Your own trades, approvals and the protective 5-min stop still run."
      }
      onPointerDown={(e) => {
        if (e.button === 0) start();
      }}
      onPointerUp={cancel}
      onPointerLeave={cancel}
      onPointerCancel={cancel}
      onKeyDown={(e) => {
        if (e.key === " " || e.key === "Enter") {
          e.preventDefault();
          start();
        }
      }}
      onKeyUp={(e) => {
        if (e.key === " " || e.key === "Enter") cancel();
      }}
      onContextMenu={(e) => e.preventDefault()}
    >
      <span className={css.pauseFill} aria-hidden="true" />
      <span className={css.pauseGlyph} aria-hidden="true">❚❚</span>
      <span className={css.pauseText}>{mut.isPending ? "Pausing…" : holding ? "Hold…" : big ? "Hold to pause the agent" : "Pause"}</span>
      {err && <span className="pill alert">err</span>}
    </button>
  );
}

/** Violet, pulsing count of proposals waiting for a tap. */
export function PendingChip() {
  const { data } = useAgentState();
  const n = data?.pending ?? 0;
  if (!n) return null;
  return (
    <Link href="/agent" className={`pill alert ${css.pulse}`} data-testid="pending-chip" title={`${n} order${n === 1 ? "" : "s"} waiting for your approval`}>
      {n} to approve
    </Link>
  );
}

/** Notifications + sound toggles with test buttons. */
export function NotifySoundControls({ dense = false }: { dense?: boolean }) {
  const notifyOn = usePref(NOTIFY_KEY);
  const soundOn = usePref(SOUND_KEY);
  const perm = useNotifyPermission();
  const permText =
    perm === "unsupported" ? "not supported here" : perm === "denied" ? "blocked in browser settings" : perm === "granted" ? "allowed" : "not asked yet";
  return (
    <div className={css.prefs} data-dense={dense || undefined}>
      <div className={css.prefRow}>
        <span className={css.prefKey}>Notify</span>
        <OnOff
          on={notifyOn && perm === "granted"}
          disabled={perm === "unsupported" || perm === "denied"}
          onChange={(v) => (v ? void enableNotifications() : setPref(NOTIFY_KEY, "off"))}
          label="Browser notifications"
        />
        <button
          type="button"
          className={css.mini}
          disabled={perm !== "granted"}
          onClick={() =>
            notifyEvent(
              { id: Date.now(), kind: "proposal", title: "Test — approvals will look like this", symbol: "TEST", detail: "Click to focus the terminal." },
              () => undefined,
            )
          }
        >
          Test
        </button>
        <span className={css.prefNote}>{permText}</span>
      </div>
      {!dense && (
        <p className={css.prefHelp}>
          OS notifications while the terminal is in the background: every approval request, and anything watch-level or above.
        </p>
      )}
      <div className={css.prefRow}>
        <span className={css.prefKey}>Sound</span>
        <OnOff
          on={soundOn}
          onChange={(v) => {
            if (v) {
              unlockAudio();
              setPref(SOUND_KEY, "on");
              playCue("fill", true);
            } else setPref(SOUND_KEY, "off");
          }}
          label="Sound cues"
        />
        <button
          type="button"
          className={css.mini}
          onClick={() => {
            unlockAudio();
            playCue("approval", true);
          }}
        >
          Test
        </button>
        <span className={css.prefNote}>synthesized · off by default</span>
      </div>
      {!dense && (
        <p className={css.prefHelp}>Opening/closing bell, fills, stop sells, approvals, alert and Loop fires, PAUSE.</p>
      )}
    </div>
  );
}

function OnOff({ on, onChange, disabled, label }: { on: boolean; onChange: (v: boolean) => void; disabled?: boolean; label: string }) {
  return (
    <div className="seg-group" role="group" aria-label={label}>
      {(["on", "off"] as const).map((v) => (
        <button key={v} type="button" className="seg-btn" aria-pressed={(v === "on") === on} disabled={disabled} onClick={() => (v === "on") !== on && onChange(v === "on")}>
          {v.toUpperCase()}
        </button>
      ))}
    </div>
  );
}

/** Gear → popover: notifications, sound, motion. */
export function AgentSettings() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return (
    <div className={css.settings} ref={ref}>
      <button
        type="button"
        className={css.gear}
        aria-label="Notifications, sound and motion settings"
        aria-expanded={open}
        title="Notifications · sound · motion"
        onClick={() => setOpen((o) => !o)}
      >
        <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
          <path
            fill="currentColor"
            d="M9.4 1l.3 1.8c.5.2.9.4 1.3.7l1.7-.7 1.4 2.4-1.4 1.1c.1.5.1 1 0 1.5l1.4 1.1-1.4 2.4-1.7-.7c-.4.3-.8.5-1.3.7L9.4 15H6.6l-.3-1.8c-.5-.2-.9-.4-1.3-.7l-1.7.7-1.4-2.4 1.4-1.1a4 4 0 0 1 0-1.5L1.9 7.1l1.4-2.4 1.7.7c.4-.3.8-.5 1.3-.7L6.6 1h2.8zM8 5.6a2.4 2.4 0 1 0 0 4.8 2.4 2.4 0 0 0 0-4.8z"
          />
        </svg>
      </button>
      {open && (
        <div className={css.pop} role="dialog" aria-label="Terminal settings">
          <div className={css.popHead}>
            <span className="panel-code">SET</span>
            <span className="panel-title">Alerts · sound · motion</span>
          </div>
          <NotifySoundControls />
          <div className={css.prefRow} style={{ marginTop: 6 }}>
            <span className={css.prefKey}>Motion</span>
            <MotionToggle />
          </div>
        </div>
      )}
    </div>
  );
}
