"use client";

// The Ask AI panel: a button, a loading state, then numbered fix steps that link to the past
// tickets they came from. A client component, because it has state (the answer, loading).
// The backend call itself happens in the askAi server action, so the backend stays private.
import Link from "next/link";
import { useState, useTransition } from "react";

import type { Source, Suggestion } from "@/lib/api";

import { askAi } from "../actions";

type Props = { number: string; initial: Suggestion | null };

export function AskAiPanel({ number, initial }: Props) {
  const [suggestion, setSuggestion] = useState<Suggestion | null>(initial);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [pending, startTransition] = useTransition();

  function ask() {
    setError(null);
    setCopied(false);
    startTransition(async () => {
      const result = await askAi(number);
      if (result.ok) setSuggestion(result.suggestion);
      else setError(result.error);
    });
  }

  // "Copy to work note" only fills in the work note box. An engineer reads it, edits it and
  // adds it with their name: the AI never writes to a ticket by itself.
  function copyToWorkNote(s: Suggestion) {
    const box = document.getElementById("work-note-body") as HTMLTextAreaElement | null;
    if (!box) return;
    box.value = workNoteText(s);
    box.scrollIntoView({ behavior: "smooth", block: "center" });
    box.focus();
    setCopied(true);
  }

  return (
    <section className="card ask-ai">
      <div className="page-head">
        <h2>Ask AI</h2>
        <button type="button" onClick={ask} disabled={pending}>
          {pending ? "Thinking…" : suggestion ? "Ask again" : "Suggest a fix"}
        </button>
      </div>
      {!suggestion && !pending && !error && (
        <p className="muted">
          Suggests fix steps from similar resolved tickets, with a link to each ticket it used.
        </p>
      )}
      {pending && <p className="muted">Searching similar resolved tickets and asking the model…</p>}
      {error && <p className="error">Ask AI failed: {error}</p>}
      {suggestion && !pending && (
        <Answer s={suggestion} copied={copied} onCopy={() => copyToWorkNote(suggestion)} />
      )}
    </section>
  );
}

function Answer({ s, copied, onCopy }: { s: Suggestion; copied: boolean; onCopy: () => void }) {
  const sources = new Map(s.sources.map((src) => [src.number, src]));
  const { answer } = s;
  return (
    <div>
      {answer.no_good_match && (
        <p className="banner">
          No closely matching resolved ticket was found. Steps without a ticket link are general
          advice, not from history.
        </p>
      )}
      <p>
        <strong>{answer.summary}</strong>{" "}
        <span className={`pill conf-${answer.confidence}`}>{answer.confidence} confidence</span>
      </p>
      <ol className="steps">
        {answer.steps.map((step, i) => (
          <li key={i}>
            {step.text}{" "}
            {step.citations.length > 0 ? (
              step.citations.map((c) => <Citation key={c} number={c} source={sources.get(c)} />)
            ) : (
              <span className="pill">general advice</span>
            )}
          </li>
        ))}
      </ol>
      {s.warnings.map((w) => (
        <p key={w} className="warning small">
          {w}
        </p>
      ))}
      <div className="row">
        <button type="button" onClick={onCopy}>
          Copy to work note
        </button>
        {copied && (
          <span className="muted small">Copied below. Review it, then add your name.</span>
        )}
      </div>
      <details className="small">
        <summary>
          Based on {s.sources.length} past ticket{s.sources.length === 1 ? "" : "s"}
        </summary>
        <ul className="sources">
          {s.sources.map((src) => (
            <li key={src.number}>
              <Link href={`/tickets/${src.number}`}>{src.number}</Link> {src.short_description}
              {src.cosine !== null && (
                <span className="muted"> · similarity {src.cosine.toFixed(2)}</span>
              )}
              {src.cited && <span className="pill">cited</span>}
            </li>
          ))}
        </ul>
      </details>
      <p className="muted small">
        {s.model} · prompt {s.prompt_version} · {s.usage.input_tokens.toLocaleString()} in /{" "}
        {s.usage.output_tokens.toLocaleString()} out tokens · ${s.usage.cost_usd.toFixed(4)} ·{" "}
        {(s.timings.total_ms / 1000).toFixed(1)} s (search {s.timings.search_ms} ms)
      </p>
    </div>
  );
}

function Citation({ number, source }: { number: string; source?: Source }) {
  return (
    <Link href={`/tickets/${number}`} className="citation" title={source?.short_description}>
      {number}
    </Link>
  );
}

function workNoteText(s: Suggestion): string {
  const steps = s.answer.steps.map((step, i) => {
    const refs = step.citations.length ? ` (${step.citations.join(", ")})` : "";
    return `${i + 1}. ${step.text}${refs}`;
  });
  return [`AI suggestion: ${s.answer.summary}`, ...steps].join("\n");
}
