// Streaming proxy for Ask AI: the browser calls this route, this route calls the backend and
// passes its Server-Sent Events straight through. Server actions can't stream, and this way
// the backend's address still never reaches the browser.
import { authHeader, BACKEND_URL } from "@/lib/api";

export const dynamic = "force-dynamic";

const MODES = new Set(["pipeline", "agent"]);

export async function POST(request: Request, ctx: { params: Promise<{ number: string }> }) {
  const { number } = await ctx.params;
  const query = new URL(request.url).searchParams;
  const mode = query.get("mode") ?? "pipeline";
  const fresh = query.get("fresh") === "true"; // "Ask again": skip the answer cache
  // Only pass on values we expect, so this route can't be used to reach other backend paths.
  if (!/^INC\d{7}$/.test(number) || !MODES.has(mode)) {
    return Response.json({ detail: "Bad request" }, { status: 400 });
  }
  // The login cookie, sent on as a Bearer token. No cookie: the backend answers 401.
  const auth = await authHeader();

  let upstream: Response;
  try {
    const url = `${BACKEND_URL}/tickets/${number}/ask?stream=true&mode=${mode}&fresh=${fresh}`;
    upstream = await fetch(url, {
      method: "POST",
      headers: auth,
      cache: "no-store",
      // If the user leaves the page, stop the backend work too.
      signal: request.signal,
    });
  } catch {
    return Response.json({ detail: "Could not reach the backend." }, { status: 502 });
  }

  if (!upstream.ok || !upstream.body) {
    const body = await upstream.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : upstream.statusText;
    // 429 (rate limit or daily budget): pass Retry-After on, so the browser knows when to retry.
    const retry = upstream.headers.get("Retry-After");
    return Response.json(
      { detail: retry ? `${detail} (retry in ${retry} s)` : detail },
      { status: upstream.status, headers: retry ? { "Retry-After": retry } : undefined },
    );
  }

  return new Response(upstream.body, {
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      "X-Accel-Buffering": "no",
    },
  });
}
