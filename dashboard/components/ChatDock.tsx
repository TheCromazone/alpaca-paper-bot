"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { chatStatus, streamChat, type ChatEvent, type ChatStatus, type ChartSpec } from "@/lib/chat";
import { ChatChart } from "./ChatChart";
import {
  asReview,
  familyOf,
  ReviewCard,
  ThinkingBlock,
  ToolCard,
  TurnFooter,
  TurnStatus,
  type Phase,
  type ReviewItem,
  type ThinkingItem,
  type ToolItem,
} from "./DeskActivity";
import { useFocusHold } from "./agent/shared";

/**
 * The Desk — agentic chat drawer over the local Ollama model.
 *
 * Mounted once in the root layout so it rides along on every page. Streams
 * `/chat` events, renders the live train of thought (DeskActivity.tsx),
 * confirmation cards and inline charts, invalidates every TanStack query
 * when the agent changed something, and follows `navigate` events with the
 * router. The transcript and session id persist in localStorage so a reload
 * (or a Turbopack rebuild) doesn't wipe the conversation; the server keeps
 * the model-side context in memory.
 */

type ConfirmItem = {
  k: "confirm";
  id: string;
  tool: string;
  label: string;
  summary: string;
  state: "open" | "approved" | "declined" | "stale";
};
type Item =
  | { k: "user"; text: string; at?: number }
  | { k: "assistant"; text: string }
  | ThinkingItem
  | ToolItem
  | ConfirmItem
  | ReviewItem
  | { k: "chart"; spec: ChartSpec }
  | { k: "sys"; text: string }
  | { k: "footer"; steps: number; secs: number };

const STORE = "cromaz_desk_v1";
const MAX_ITEMS = 300;
const CHIPS = [
  { l: "Today's recap", q: "What did the bot do today, and how did it go?" },
  { l: "Beating SPY?", q: "Chart our equity vs SPY over the last 30 days and tell me whether we're beating the market." },
  { l: "Risk check", q: "Which positions are closest to their stop or furthest under cost? Would you cut any of them, and why?" },
  { l: "Earnings watch", q: "Do any of our holdings report earnings in the next 7 days? What should the bot do about them?" },
];

let seq = 0;
const uid = () => `${Date.now().toString(36)}_${seq++}`;

type Stored = { items: Item[]; sid: string | null; model: string };
const EMPTY: Stored = { items: [], sid: null, model: "" };

/** Read the persisted transcript. Runs in lazy state initializers, so it is
 *  a no-op on the server; the dock renders nothing until hydration is done
 *  (see `isClient`), which keeps server and client markup identical. */
function readStore(): Stored {
  if (typeof window === "undefined") return EMPTY;
  try {
    const s = JSON.parse(localStorage.getItem(STORE) || "null") as Partial<Stored> | null;
    if (!s) return EMPTY;
    return {
      items: (s.items ?? []).map((it) => {
        if (it.k === "confirm" && it.state === "open") return { ...it, state: "stale" as const };
        if (it.k === "tool" && it.status === "start") return { ...it, status: "error" as const, message: "interrupted" };
        return it;
      }),
      sid: s.sid ?? null,
      model: s.model ?? "",
    };
  } catch {
    return EMPTY;
  }
}

const noop = () => () => {};

/** A trailing thinking block is finished the moment anything else arrives. */
function closeThinking(xs: Item[], at: number): Item[] {
  const last = xs[xs.length - 1];
  if (last && last.k === "thinking" && !last.endedAt) {
    const c = xs.slice();
    c[c.length - 1] = { ...last, endedAt: at };
    return c;
  }
  return xs;
}

// ---- markdown-lite → React (no innerHTML) ----------------------------------

function inline(t: string): ReactNode[] {
  return t
    .split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
    .filter(Boolean)
    .map((part, i) => {
      if (part.startsWith("**") && part.endsWith("**")) return <strong key={i}>{part.slice(2, -2)}</strong>;
      if (part.startsWith("`") && part.endsWith("`")) return <code key={i}>{part.slice(1, -1)}</code>;
      return part;
    });
}

function Md({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const L: "ol" | "ul" = list.ordered ? "ol" : "ul";
    blocks.push(
      <L key={blocks.length}>
        {list.items.map((it, i) => (
          <li key={i}>{inline(it)}</li>
        ))}
      </L>,
    );
    list = null;
  };
  for (const ln of text.split("\n")) {
    const m = ln.match(/^\s*(?:[-*•]|(\d+)\.)\s+(.*)$/);
    if (m) {
      const ordered = m[1] !== undefined;
      if (!list || list.ordered !== ordered) {
        flush();
        list = { ordered, items: [] };
      }
      list.items.push(m[2]);
      continue;
    }
    flush();
    const h = ln.match(/^\s*#{1,4}\s+(.*)$/);
    if (h) {
      blocks.push(
        <p key={blocks.length}>
          <strong>{inline(h[1])}</strong>
        </p>,
      );
      continue;
    }
    if (ln.trim()) blocks.push(<p key={blocks.length}>{inline(ln)}</p>);
  }
  flush();
  return <>{blocks}</>;
}

function short(v: unknown): string {
  const s = typeof v === "string" ? v : JSON.stringify(v);
  return s.length > 300 ? s.slice(0, 297) + "…" : s;
}

// ---- rows ------------------------------------------------------------------

function Row({ it, live, busy, onDecide }: { it: Item; live: boolean; busy: boolean; onDecide: (id: string, ok: boolean) => void }) {
  switch (it.k) {
    case "user":
      return <div className="chat-msg user">{it.text}</div>;
    case "assistant":
      return (
        <div className={`chat-msg assistant${live ? " live" : ""}`} data-testid="desk-answer">
          <Md text={it.text} />
          {live && <span className="desk-caret" aria-hidden="true" />}
        </div>
      );
    case "sys":
      return <div className="chat-msg sys">{it.text}</div>;
    case "thinking":
      return <ThinkingBlock it={it} live={live && !it.endedAt} />;
    case "tool":
      return <ToolCard it={it} />;
    case "chart":
      return <ChatChart spec={it.spec} />;
    case "review":
      return <ReviewCard it={it} />;
    case "footer":
      return <TurnFooter steps={it.steps} secs={it.secs} />;
    case "confirm":
      return (
        <div className={`chat-confirm ${it.state}`} data-testid="desk-confirm">
          <div className="k">
            {it.state === "open"
              ? `Needs your OK · ${it.label}`
              : it.state === "approved"
                ? `Approved · ${it.label}`
                : it.state === "declined"
                  ? `Cancelled · ${it.label}`
                  : `Expired · ${it.label}`}
          </div>
          <div className="s">{it.summary}</div>
          {it.state === "open" && (
            <div className="b">
              <button type="button" className="chat-btn ghost" disabled={busy} onClick={() => onDecide(it.id, false)}>
                CANCEL
              </button>
              <button type="button" className="chat-btn cta" disabled={busy} onClick={() => onDecide(it.id, true)} data-testid="desk-approve">
                DO IT
              </button>
            </div>
          )}
        </div>
      );
  }
}

/** Which phase the live status line should show, from the newest item. */
function livePhase(last: Item | undefined, turnStart: number): { phase: Phase; label: string; since: number } {
  if (last?.k === "tool" && last.status === "start")
    return { phase: familyOf(last.name, last.write), label: last.label, since: last.startedAt ?? turnStart };
  if (last?.k === "thinking" && !last.endedAt) return { phase: "thinking", label: "Thinking", since: last.startedAt ?? turnStart };
  if (last?.k === "assistant") return { phase: "composing", label: "Writing", since: turnStart };
  return { phase: "thinking", label: "Thinking", since: turnStart };
}

// ---- the dock --------------------------------------------------------------

export function ChatDock() {
  const qc = useQueryClient();
  const router = useRouter();
  // false during SSR + hydration, true afterwards — the dock only renders
  // once we can trust localStorage, so there is nothing to mismatch.
  const isClient = useSyncExternalStore(noop, () => true, () => false);
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Item[]>(() => readStore().items);
  const [sid, setSid] = useState<string | null>(() => readStore().sid);
  const [model, setModel] = useState(() => readStore().model);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [turnStart, setTurnStart] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const invalidateRef = useRef(false);
  const stepsRef = useRef(0);

  useEffect(() => {
    if (!isClient) return;
    try {
      localStorage.setItem(STORE, JSON.stringify({ items: items.slice(-MAX_ITEMS), sid, model }));
    } catch {
      /* storage unavailable */
    }
  }, [isClient, items, sid, model]);

  const { data: status } = useQuery<ChatStatus>({
    queryKey: ["chatStatus"],
    queryFn: chatStatus,
    refetchInterval: open ? 30_000 : 90_000,
    retry: false,
  });
  const models = status?.models ?? [];
  // The user's pick wins while it's installed; otherwise the API's default.
  const activeModel = model && models.some((m) => m.name === model) ? model : (status?.default ?? "");

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [items, busy]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    if (open) setTimeout(() => taRef.current?.focus(), 220);
  }, [open]);
  // Other surfaces (ALRT's "Loops → ask the Desk") open the dock pre-filled:
  // window.dispatchEvent(new CustomEvent("cromaz:desk-prefill", { detail: { text } })).
  useEffect(() => {
    const onPrefill = (e: Event) => {
      const d = (e as CustomEvent<{ text?: string } | string>).detail;
      const text = typeof d === "string" ? d : (d?.text ?? "");
      setOpen(true);
      setInput(text);
      setTimeout(() => {
        const ta = taRef.current;
        if (!ta) return;
        ta.focus();
        ta.setSelectionRange(text.length, text.length);
      }, 240);
    };
    window.addEventListener("cromaz:desk-prefill", onPrefill);
    return () => window.removeEventListener("cromaz:desk-prefill", onPrefill);
  }, []);

  const push = useCallback((it: Item) => setItems((xs) => [...xs, it]), []);

  const onEvent = useCallback(
    (ev: ChatEvent) => {
      const at = Date.now();
      switch (ev.t) {
        case "sid":
          setSid(ev.sid);
          if (ev.model) setModel(ev.model);
          break;
        case "text":
          setItems((xs) => {
            xs = closeThinking(xs, at);
            const last = xs[xs.length - 1];
            if (last && last.k === "assistant") {
              const c = xs.slice();
              c[c.length - 1] = { ...last, text: last.text + ev.d };
              return c;
            }
            return [...xs, { k: "assistant", text: ev.d }];
          });
          break;
        case "thinking":
          setItems((xs) => {
            const last = xs[xs.length - 1];
            if (last && last.k === "thinking" && !last.endedAt) {
              const c = xs.slice();
              c[c.length - 1] = { ...last, text: last.text + ev.d };
              return c;
            }
            stepsRef.current += 1;
            return [...xs, { k: "thinking", text: ev.d, startedAt: at }];
          });
          break;
        case "tool":
          if (ev.status === "start") {
            stepsRef.current += 1;
            setItems((xs) => [
              ...closeThinking(xs, at),
              { k: "tool", id: uid(), name: ev.name, label: ev.label, status: "start", write: ev.write, startedAt: at },
            ]);
          } else {
            setItems((xs) => {
              xs = closeThinking(xs, at);
              for (let i = xs.length - 1; i >= 0; i--) {
                const it = xs[i];
                if (it.k === "tool" && it.name === ev.name && it.status === "start") {
                  const c = xs.slice();
                  c[i] = { ...it, status: ev.status, message: ev.message, endedAt: at, ms: ev.ms };
                  return c;
                }
              }
              stepsRef.current += 1;
              return [
                ...xs,
                { k: "tool", id: uid(), name: ev.name, label: ev.label, status: ev.status, message: ev.message, write: ev.write, startedAt: at, endedAt: at },
              ];
            });
            if (ev.status === "done" && ev.write && ev.result !== undefined) push({ k: "sys", text: short(ev.result) });
            // What-if tile for review_trade (rendered when the API sends the result on the done event).
            const review = ev.status === "done" && ev.name === "review_trade" ? asReview(ev.result) : null;
            if (review) push({ k: "review", result: review });
          }
          break;
        case "confirm":
          setItems((xs) => [
            ...closeThinking(xs, at),
            { k: "confirm", id: ev.id, tool: ev.tool, label: ev.label, summary: ev.summary, state: "open" },
          ]);
          break;
        case "chart":
          push({ k: "chart", spec: ev.spec });
          break;
        case "navigate":
          router.push(ev.path);
          break;
        case "invalidate":
          invalidateRef.current = true;
          break;
        case "error":
          setItems((xs) => [...closeThinking(xs, at), { k: "sys", text: ev.message }]);
          break;
        case "done":
          setItems((xs) => closeThinking(xs, at));
          break;
      }
    },
    [push, router],
  );

  const stream = useCallback(
    async (path: "/chat" | "/chat/confirm", body: Record<string, unknown>) => {
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      const started = Date.now();
      stepsRef.current = 0;
      setTurnStart(started);
      setBusy(true);
      try {
        await streamChat(path, body, onEvent, ctrl.signal);
      } catch (e) {
        const err = e as Error;
        if (err.name !== "AbortError") push({ k: "sys", text: err.message || "request failed" });
      } finally {
        abortRef.current = null;
        setBusy(false);
        const steps = stepsRef.current;
        const secs = Math.max(1, Math.round((Date.now() - started) / 1000));
        setItems((xs) => {
          xs = closeThinking(xs, Date.now());
          const last = xs[xs.length - 1];
          // No footer while a card is still waiting on the user — the turn isn't over.
          if (steps === 0 || (last && last.k === "confirm" && last.state === "open")) return xs;
          return [...xs, { k: "footer", steps, secs }];
        });
        if (invalidateRef.current) {
          invalidateRef.current = false;
          void qc.invalidateQueries();
        }
      }
    },
    [onEvent, push, qc],
  );

  const ask = useCallback(
    (text: string) => {
      const t = text.trim();
      if (!t || busy) return;
      setInput("");
      if (taRef.current) taRef.current.style.height = "auto";
      setItems((xs) => [
        ...xs.map((it) => (it.k === "confirm" && it.state === "open" ? { ...it, state: "stale" as const } : it)),
        { k: "user", text: t, at: Date.now() },
      ]);
      void stream("/chat", { sid, text: t, model: activeModel || undefined });
    },
    [busy, sid, activeModel, stream],
  );

  const decide = useCallback(
    (id: string, approved: boolean) => {
      if (busy) return;
      setItems((xs) => xs.map((it) => (it.k === "confirm" && it.id === id ? { ...it, state: approved ? "approved" : "declined" } : it)));
      void stream("/chat/confirm", { sid, id, approved });
    },
    [busy, sid, stream],
  );

  const stop = () => abortRef.current?.abort();
  const newChat = () => {
    if (busy) stop();
    setSid(null);
    setItems([{ k: "sys", text: "New conversation." }]);
  };
  const changeModel = (m: string) => {
    if (busy) stop();
    setModel(m);
    setSid(null);
    push({ k: "sys", text: `Model → ${m}. New conversation.` });
  };

  // Focus mode (motion layer dims the chrome) while the Desk streams or a
  // confirm card waits on the user.
  useFocusHold(open && (busy || items.some((it) => it.k === "confirm" && it.state === "open")));

  const dot = busy ? "run" : status ? (status.ok ? "ok" : "bad") : "";
  const live = busy ? livePhase(items[items.length - 1], turnStart) : null;
  const heldElsewhere =
    !!status?.ok && !!status.loaded_context && !!status.num_ctx && status.loaded_context !== status.num_ctx;
  const stateText = !status
    ? "checking Ollama…"
    : !status.ok
      ? status.hint
      : busy
        ? "working…"
        : heldElsewhere
          ? `ready · another app holds the model at ${Math.round((status.loaded_context ?? 0) / 1024)}k, first reply reloads it (~20s)`
          : "ready";

  if (!isClient) return null;

  return (
    <>
      <button
        type="button"
        className={`chat-fab${open ? " open" : ""}`}
        onClick={() => setOpen(true)}
        aria-label="Open the Desk"
        data-testid="desk-fab"
      >
        <span className={`chat-dot ${dot}`} />
        THE DESK
      </button>

      <aside className={`chat-dock${open ? " open" : ""}`} aria-label="The Desk" inert={!open} data-testid="desk-dock">
        <div className="chat-head">
          <div className="chat-title">
            <span className={`chat-dot ${dot}`} />
            The Desk
            <span className="chat-sub">LOCAL · {activeModel || "no model"}</span>
          </div>
          <button type="button" className="chat-x" onClick={() => setOpen(false)} aria-label="Close">
            ×
          </button>
        </div>

        <div className="chat-bar">
          <select value={activeModel} onChange={(e) => changeModel(e.target.value)} aria-label="Model" disabled={!models.length}>
            {models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name}
                {m.size ? ` (${m.size})` : ""}
              </option>
            ))}
            {!models.length && <option value="">{status ? "no models" : "…"}</option>}
          </select>
          <span className="chat-state" data-testid="desk-state" title={stateText ?? undefined}>
            {stateText}
          </span>
          <button type="button" className="chat-pill" onClick={newChat}>
            New chat
          </button>
        </div>

        <div className="chat-log" ref={logRef} data-testid="desk-log">
          {items.length === 0 && (
            <div className="chat-msg sys">
              Ask about the book, the routines, or the market. Trades, dial moves, strategy edits and routine
              runs always wait for your OK.
            </div>
          )}
          {items.map((it, i) => (
            <Row key={i} it={it} live={busy && i === items.length - 1} busy={busy} onDecide={decide} />
          ))}
          {live && <TurnStatus phase={live.phase} label={live.label} since={live.since} />}
        </div>

        <div className="chat-chips">
          {CHIPS.map((c) => (
            <button key={c.l} type="button" className="chat-pill" disabled={busy} onClick={() => ask(c.q)}>
              {c.l}
            </button>
          ))}
        </div>

        <form
          className="chat-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (busy) stop();
            else ask(input);
          }}
        >
          <textarea
            ref={taRef}
            rows={1}
            value={input}
            placeholder="Ask, or tell the Desk what to change…"
            data-testid="desk-input"
            onChange={(e) => {
              setInput(e.target.value);
              e.target.style.height = "auto";
              e.target.style.height = Math.min(140, e.target.scrollHeight) + "px";
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                ask(input);
              }
            }}
          />
          <button type="submit" className={`chat-btn ${busy ? "stop" : "cta"}`} data-testid="desk-send">
            {busy ? "STOP" : "SEND"}
          </button>
        </form>
      </aside>
    </>
  );
}
