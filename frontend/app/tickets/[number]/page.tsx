import Link from "next/link";
import { notFound } from "next/navigation";

import {
  api,
  ApiError,
  formatDate,
  label,
  PRIORITIES,
  type SearchResults,
  STATUSES,
  type Suggestion,
  type SuggestionList,
  type Ticket,
} from "@/lib/api";

import { getSession, isStaff } from "@/lib/session";

import { SearchHits } from "../../components/SearchHits";
import { addWorkNote, resolveTicket, updateTicket } from "../actions";
import { AskAiPanel } from "./AskAiPanel";

export const dynamic = "force-dynamic";

type Props = { params: Promise<{ number: string }> };

async function loadTicket(number: string): Promise<Ticket> {
  try {
    return await api<Ticket>(`/tickets/${number}`);
  } catch (err) {
    if (err instanceof ApiError && (err.status === 404 || err.status === 422)) notFound();
    throw err;
  }
}

// Similar tickets are a helper: if search is down, the ticket page still works.
async function loadSimilar(number: string): Promise<SearchResults | null> {
  try {
    return await api<SearchResults>(`/tickets/${number}/similar?k=5`);
  } catch {
    return null;
  }
}

// The latest Ask AI answer, so it's still there after a page reload. Optional, like search.
async function loadLatestSuggestion(number: string): Promise<Suggestion | null> {
  try {
    const list = await api<SuggestionList>(`/tickets/${number}/suggestions?limit=1`);
    return list.items[0] ?? null;
  } catch {
    return null;
  }
}

export default async function TicketPage({ params }: Props) {
  const { number } = await params;
  // Requesters see their ticket and its progress; working it is for engineers. (The backend
  // refuses those calls for requesters anyway; this just doesn't offer them.)
  const staff = isStaff(await getSession());
  // All three requests run at the same time.
  const [t, similar, latest] = await Promise.all([
    loadTicket(number),
    staff ? loadSimilar(number) : null,
    staff ? loadLatestSuggestion(number) : null,
  ]);
  const readOnly = t.status === "closed" || !staff; // requesters only look
  const resolved = t.status === "resolved";

  // .bind pre-fills the ticket number, so each form only sends its own fields.
  const update = updateTicket.bind(null, t.number);
  const note = addWorkNote.bind(null, t.number);
  const resolve = resolveTicket.bind(null, t.number);

  return (
    <main className="container">
      <p>
        <Link href="/tickets">← All tickets</Link>
      </p>
      <div className="page-head">
        <h1>
          {t.number}: {t.short_description}
        </h1>
      </div>
      <p className="muted">
        Opened by {t.caller} on {formatDate(t.created_at)} · {t.category}
        {t.subcategory ? ` / ${t.subcategory}` : ""}
        {t.configuration_item ? ` · ${t.configuration_item}` : ""} ·{" "}
        <span className={`pill p${t.priority[0]}`}>{label(t.priority)}</span>{" "}
        <span className={`pill s-${t.status}`}>{label(t.status)}</span>
      </p>

      <section className="card">
        <h2>Description</h2>
        <p className="pre">{t.description}</p>
      </section>

      {t.resolution_notes && (
        <section className="card resolved">
          <h2>Resolution</h2>
          <p className="pre">{t.resolution_notes}</p>
          <p className="muted">
            Resolved by {t.resolved_by}
            {t.resolved_at && ` on ${formatDate(t.resolved_at)}`}
          </p>
        </section>
      )}

      {!readOnly && !resolved && <AskAiPanel number={t.number} initial={latest} />}

      {staff && (
        <section className="card">
          <h2>Similar resolved tickets</h2>
          {similar === null ? (
            <p className="muted">Similar-ticket search is unavailable right now.</p>
          ) : similar.hits.length === 0 ? (
            <p className="muted">No similar resolved tickets yet.</p>
          ) : (
            <SearchHits hits={similar.hits} />
          )}
        </section>
      )}

      {!readOnly && (
        <section className="card">
          <h2>Update</h2>
          {/* key: remount the form after each change so the fields show the saved values. */}
          <form action={update} className="form" key={t.updated_at}>
            <div className="row">
              <label>
                Status
                <select name="status" defaultValue={t.status}>
                  {STATUSES.filter((s) => s !== "resolved" || resolved).map((s) => (
                    <option key={s} value={s}>
                      {label(s)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Priority
                <select name="priority" defaultValue={t.priority}>
                  {PRIORITIES.map((p) => (
                    <option key={p} value={p}>
                      {label(p)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Assignment group
                <input name="assignment_group" defaultValue={t.assignment_group ?? ""} />
              </label>
            </div>
            <button type="submit">Save</button>
          </form>
        </section>
      )}

      <section className="card">
        <h2>Work notes ({t.work_notes.length})</h2>
        {t.work_notes.length === 0 && <p className="muted">No work notes yet.</p>}
        <ol className="notes">
          {t.work_notes.map((n, i) => (
            <li key={i}>
              <div className="muted">
                {n.author} · {formatDate(n.created_at)}
              </div>
              <p className="pre">{n.body}</p>
            </li>
          ))}
        </ol>
        {!readOnly && (
          <form action={note} className="form">
            <textarea
              id="work-note-body"
              name="body"
              required
              rows={3}
              placeholder="What did you check or try?"
            />
            <button type="submit">Add work note</button>
          </form>
        )}
      </section>

      {!readOnly && !resolved && (
        <section className="card">
          <h2>Resolve</h2>
          <form action={resolve} className="form">
            <textarea
              name="resolution_notes"
              required
              minLength={10}
              rows={3}
              placeholder="What fixed it? This is what the AI agent will learn from."
            />
            <button type="submit">Resolve ticket</button>
          </form>
        </section>
      )}
    </main>
  );
}
