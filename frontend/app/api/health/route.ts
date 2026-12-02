// Health check for the load balancer and the deploy pipeline.
//   GET /api/health         liveness: the frontend server answers. The load balancer uses this,
//                           so a slow database never makes AWS replace a working frontend.
//   GET /api/health?deep=1  readiness of the whole stack: asks the backend's /health/ready
//                           (MongoDB, Redis, search indexes). The deploy smoke test uses this.
import { BACKEND_URL } from "@/lib/api";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const deep = new URL(request.url).searchParams.get("deep") === "1";
  if (!deep) return Response.json({ status: "ok" });

  try {
    const upstream = await fetch(`${BACKEND_URL}/health/ready`, {
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    const backend = await upstream.json().catch(() => null);
    return Response.json(
      { status: upstream.ok ? "ok" : "degraded", backend },
      { status: upstream.ok ? 200 : 503 },
    );
  } catch {
    return Response.json({ status: "down", backend: null }, { status: 503 });
  }
}
