// Streaming proxy for Ask AI: the browser calls this route, this route calls the backend and
// passes its Server-Sent Events straight through. Server actions can't stream, and this way
// the backend's address still never reaches the browser.
import { BACKEND_URL } from "@/lib/api";

export const dynamic = "force-dynamic";

const MODES = new Set(["pipeline", "agent"]);

export async function POST(request: Request, ctx: { params: Promise<{ number: string }> }) {
  const { number } = await ctx.params;
  const mode = new URL(request.url).searchParams.get("mode") ?? "pipeline";
  // Only pass on values we expect, so this route can't be used to reach other backend paths.
  if (!/^INC\d{7}$/.test(number) || !MODES.has(mode)) {
    return Response.json({ detail: "Bad request" }, { status: 400 });
  }

  let upstream: Response;
  try {
    upstream = await fetch(`${BACKEND_URL}/tickets/${number}/ask?stream=true&mode=${mode}`, {
      method: "POST",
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
    return Response.json({ detail }, { status: upstream.status });
  }

  return new Response(upstream.body, {
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      "X-Accel-Buffering": "no",
    },
  });
}
