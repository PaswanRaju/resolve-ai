import { api, ApiError, SEARCH_MODES, type SearchMode, type SearchResults } from "@/lib/api";

import { SearchHits } from "../components/SearchHits";

export const dynamic = "force-dynamic";

type Props = { searchParams: Promise<{ q?: string; mode?: string }> };

const MODE_HELP: Record<SearchMode, string> = {
  hybrid: "meaning and keywords, merged with Reciprocal Rank Fusion",
  vector: "meaning only (embeddings)",
  keyword: "exact words only (BM25)",
};

export default async function SearchPage({ searchParams }: Props) {
  const { q = "", mode: rawMode = "hybrid" } = await searchParams;
  const mode = (SEARCH_MODES as string[]).includes(rawMode) ? (rawMode as SearchMode) : "hybrid";

  let results: SearchResults | null = null;
  let error: string | null = null;
  if (q.trim().length >= 3) {
    try {
      results = await api<SearchResults>("/search", {
        method: "POST",
        body: JSON.stringify({ q, mode, k: 10 }),
      });
    } catch (err) {
      if (!(err instanceof ApiError)) throw err;
      error = err.message;
    }
  }

  return (
    <main className="container wide">
      <h1>Search past fixes</h1>
      <p className="muted">
        Describe a problem in your own words. Searches resolved and closed tickets.
      </p>

      {/* A GET form: the query and mode live in the URL, so a search can be shared. */}
      <form className="filters" method="get">
        <input
          name="q"
          placeholder="e.g. GP keeps kicking me out when I work from home"
          defaultValue={q}
          aria-label="Problem description"
          minLength={3}
        />
        <select name="mode" defaultValue={mode} aria-label="Search mode">
          {SEARCH_MODES.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <button type="submit">Search</button>
      </form>
      <p className="muted small">
        {mode}: {MODE_HELP[mode]}
      </p>

      {error && <p className="error">Search is unavailable: {error}</p>}
      {results &&
        (results.hits.length === 0 ? (
          <p className="muted">No similar resolved tickets found.</p>
        ) : (
          <SearchHits hits={results.hits} />
        ))}
    </main>
  );
}
