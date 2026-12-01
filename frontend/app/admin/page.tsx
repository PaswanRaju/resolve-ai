import Link from "next/link";
import { notFound } from "next/navigation";

import { api, type AdminStats } from "@/lib/api";
import { getSession } from "@/lib/session";

export const dynamic = "force-dynamic";

function pct(n: number | null | undefined): string {
  return n === null || n === undefined ? "n/a" : `${Math.round(n * 100)}%`;
}

function hitRate(cache: Record<string, number> | undefined, name: string): string {
  const hit = cache?.[`${name}:hit`] ?? 0;
  const miss = cache?.[`${name}:miss`] ?? 0;
  return hit + miss === 0 ? "n/a" : `${pct(hit / (hit + miss))} of ${hit + miss}`;
}

export default async function AdminPage() {
  if ((await getSession())?.role !== "admin") notFound();
  const s = await api<AdminStats>("/admin/stats");
  const f = s.feedback;

  return (
    <main className="container wide">
      <h1>Admin</h1>

      <section className="card">
        <h2>Is Ask AI helping?</h2>
        <div className="stats">
          <Stat label="Answers" value={f.answers} />
          <Stat label="With feedback" value={f.with_feedback} />
          <Stat label="Helpful (👍 of rated)" value={pct(f.helpful_rate)} />
          <Stat label="👍 / 👎" value={`${f.up} / ${f.down}`} />
          <Stat label="“This fixed it”" value={f.fixed_it} />
        </div>
      </section>

      <section className="card">
        <h2>Cost and caching</h2>
        {s.budget ? (
          <div className="stats">
            <Stat
              label="Spent today (estimate)"
              value={`$${s.budget.spent_today_usd.toFixed(4)}`}
            />
            <Stat label="Daily budget" value={`$${s.budget.daily_budget_usd.toFixed(2)}`} />
            <Stat label="Answer cache hits" value={hitRate(s.cache, "answer")} />
            <Stat label="Search cache hits" value={hitRate(s.cache, "search")} />
            <Stat label="Embedding cache hits" value={hitRate(s.cache, "embedding")} />
          </div>
        ) : (
          <p className="error">{s.redis_error}</p>
        )}
        {s.per_day.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Day (UTC)</th>
                  <th>Answers</th>
                  <th>Tokens in / out</th>
                  <th>Cost</th>
                  <th>Avg. time</th>
                </tr>
              </thead>
              <tbody>
                {s.per_day.map((d) => (
                  <tr key={d.day}>
                    <td>{d.day}</td>
                    <td>{d.answers}</td>
                    <td>
                      {d.input_tokens.toLocaleString()} / {d.output_tokens.toLocaleString()}
                    </td>
                    <td>${d.cost_usd.toFixed(4)}</td>
                    <td>{(d.avg_total_ms / 1000).toFixed(1)} s</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card">
        <h2>Most cited past tickets</h2>
        {s.most_cited.length === 0 ? (
          <p className="muted">No citations yet.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ticket</th>
                  <th>Cited</th>
                  <th>👍 / 👎 on those answers</th>
                </tr>
              </thead>
              <tbody>
                {s.most_cited.map((c) => (
                  <tr key={c.number}>
                    <td>
                      <Link href={`/tickets/${c.number}`}>{c.number}</Link> {c.short_description}
                    </td>
                    <td>{c.cited}</td>
                    <td>
                      {c.up} / {c.down}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {s.jobs && (
        <section className="card">
          <h2>Background jobs</h2>
          <div className="stats">
            <Stat label="Jobs in stream" value={s.jobs.queued_total} />
            <Stat label="Running or waiting to retry" value={s.jobs.pending ?? "no worker yet"} />
            <Stat label="Dead letters" value={s.jobs.dead_letters} />
          </div>
          {s.jobs.recent_dead_letters.map((d) => (
            <p key={d.job_id} className="warning small">
              {d.kind} failed {d.attempts} times: {d.error}
            </p>
          ))}
        </section>
      )}
    </main>
  );
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="stat">
      <div className="value">{value}</div>
      <div className="muted small">{label}</div>
    </div>
  );
}
