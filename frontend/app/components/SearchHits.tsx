import Link from "next/link";

import { label, snippet, type SearchHit } from "@/lib/api";

// A list of matched past tickets, with how each one was found and the start of its fix.
export function SearchHits({ hits }: { hits: SearchHit[] }) {
  return (
    <ol className="hits">
      {hits.map((h) => (
        <li key={h.number}>
          <div>
            <Link href={`/tickets/${h.number}`}>{h.number}</Link> {h.short_description}{" "}
            <span className={`pill s-${h.status}`}>{label(h.status)}</span>
          </div>
          <div className="muted small">
            {h.category}
            {h.configuration_item ? ` · ${h.configuration_item}` : ""} · found by{" "}
            {h.found_by.map((f) => (
              <span key={f} className={`pill by-${f}`}>
                {f}
                {f === "vector" ? ` #${h.vector_rank}` : ` #${h.keyword_rank}`}
              </span>
            ))}{" "}
            · score {h.score.toFixed(h.score < 1 ? 3 : 1)}
          </div>
          {h.resolution_notes && <p className="fix">Fix: {snippet(h.resolution_notes)}</p>}
        </li>
      ))}
    </ol>
  );
}
