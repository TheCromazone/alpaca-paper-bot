// The Desk — client for the API's chat endpoints (SSE over fetch so we can
// send a JSON body and abort mid-stream).
import { API_BASE } from "./api";

export type ChartSpec = {
  type: "line" | "bar";
  title: string;
  y_format: "usd" | "pct" | "num";
  series: { name: string; points: { x: string; y: number }[] }[];
};

export type ChatEvent =
  | { t: "sid"; sid: string; model?: string }
  | { t: "text"; d: string }
  | { t: "thinking"; d: string }
  | {
      t: "tool";
      name: string;
      status: "start" | "done" | "error";
      label: string;
      message?: string;
      write?: boolean;
      ms?: number;
      result?: unknown;
    }
  | {
      t: "confirm";
      id: string;
      tool: string;
      label: string;
      input: Record<string, unknown>;
      summary: string;
    }
  | { t: "chart"; spec: ChartSpec }
  | { t: "navigate"; path: string }
  | { t: "invalidate" }
  | { t: "error"; message: string }
  | { t: "done" };

export type ChatStatus = {
  ok: boolean;
  url: string;
  models: { name: string; size: string | null }[];
  default: string | null;
  /** Context window the Desk requests. */
  num_ctx?: number;
  /** Context the model is currently resident with (null when not loaded).
   *  Differs from num_ctx when another local app holds it — the first
   *  Desk reply then reloads the model (~20 s). */
  loaded_context?: number | null;
  hint: string | null;
};

export async function chatStatus(): Promise<ChatStatus> {
  const r = await fetch(`${API_BASE}/chat/status`, { cache: "no-store" });
  if (!r.ok) throw new Error(`API /chat/status → ${r.status}`);
  return (await r.json()) as ChatStatus;
}

/** POST to a streaming endpoint and feed each `data:` event to `onEvent`.
 *  Resolves when the server closes the stream; rejects with AbortError when
 *  `signal` fires. */
export async function streamChat(
  path: "/chat" | "/chat/confirm",
  body: unknown,
  onEvent: (ev: ChatEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const r = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok || !r.body) {
    let detail = `API ${path} → ${r.status}`;
    try {
      const j = (await r.json()) as { detail?: unknown };
      if (typeof j.detail === "string") detail = j.detail;
    } catch {
      /* keep the status line */
    }
    throw new Error(detail);
  }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i: number;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const chunk = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const line = chunk.split("\n").find((l) => l.startsWith("data:"));
      if (!line) continue; // ": ping" keep-alives
      try {
        onEvent(JSON.parse(line.slice(5)) as ChatEvent);
      } catch {
        /* malformed frame — skip */
      }
    }
  }
}
