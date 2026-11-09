// Hosted (Vercel) only. The browser calls same-origin /api/*; this forwards
// to the PC's FastAPI through the tunnel (API_UPSTREAM) and adds the shared
// key server-side, so the key never reaches the browser. Local dev doesn't
// come through here: NEXT_PUBLIC_API_BASE is unset and API_BASE points
// straight at 127.0.0.1:8765.
import type { NextRequest } from "next/server";

// The Desk's SSE stream stays open for a whole agent turn. 300 s is the
// Hobby ceiling; a turn longer than that gets cut off.
export const maxDuration = 300;

async function forward(req: NextRequest): Promise<Response> {
  const upstream = process.env.API_UPSTREAM;
  const key = process.env.API_TOKEN;
  if (!upstream || !key) {
    return Response.json({ detail: "API_UPSTREAM / API_TOKEN not set" }, { status: 503 });
  }
  // Only these headers go upstream: never the browser's cookies (the Vercel
  // auth JWT) or anything else it sent.
  const r = await fetch(upstream + req.nextUrl.pathname.slice(4) + req.nextUrl.search, {
    method: req.method,
    headers: {
      "content-type": req.headers.get("content-type") ?? "application/json",
      "x-api-key": key,
    },
    body: req.method === "GET" ? undefined : await req.text(),
    signal: req.signal,
    cache: "no-store",
  });
  return new Response(r.body, {
    status: r.status,
    headers: {
      "content-type": r.headers.get("content-type") ?? "application/json",
      "cache-control": "no-store",
    },
  });
}

export { forward as GET, forward as POST };
