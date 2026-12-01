"use client";

// The Ask AI panel: a button, live progress, then numbered fix steps that link to the past
// tickets they came from. A client component, because it has state (the answer, progress).
// It calls our own route (/api/tickets/.../ask), which streams the backend's progress events
// through, so the backend address stays private.
import Link from "next/link";
import { useRef, useState, useTransition } from "react";

import type { AskMode, Rating, Source, Suggestion } from "@/lib/api";

import { sendFeedback } from "../actions";

type Props = { number: string; initial: Suggestion | null };

// Server-Sent Events arrive as text blocks separated by a blank line:
//   event: status
//   data: {"message": "..."}
type Event = { event: string; data: Record<string, unknown> };

function parseBlock(block: string): Event | null {
  let event = "message";
  let data = "";
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) event = line.slice(7);
    else if (line.startsWith("data: ")) data += line.slice(6);
  }
  return data ? { event, data: JSON.parse(data) } : null;
}

function describe(e: Event): string | null {
  if (e.event === "status") return String(e.data.message);
  if (e.event === "tool") {
    const args = Object.values(e.data.arguments as Record<string, unknown>).join(", ");
    return `Agent: ${e.data.name}(${args})`;
  }
  if (e.event === "tool_result") return `→ ${e.data.summary}`;
  return null;
}

export function AskAiPanel({ number, initial }: Props) {
  const [suggestion, setSuggestion] = useState<Suggestion | null>(initial);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [pending, setPending] = useState(false);
  const [progress, setProgress] = useState<string[]>([]);
  const [mode, setMode] = useState<AskMode>(initial?.mode ?? "pipeline");
  const abort = useRef<AbortController | null>(null);

  // "Ask again" (when an answer is showing) skips the answer cache and asks the model anew.
  async function ask() {
    const fresh = suggestion !== null;
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setError(null);
    setCopied(false);
    setProgress([]);
    setPending(true);
    try {
      const query = `mode=${mode}${fresh ? "&fresh=true" : ""}`;
      const res = await fetch(`/api/tickets/${number}/ask?${query}`, {
        method: "POST",
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail ?? res.statusText);
      }
      // Read the stream chunk by chunk; a chunk can hold part of an event, or several.
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          const e = parseBlock(block);
          if (!e) continue;
          if (e.event === "suggestion") setSuggestion(e.data as unknown as Suggestion);
          else if (e.event === "error") throw new Error(String(e.data.detail));
          else {
            const line = describe(e);
            if (line) setProgress((p) => [...p, line]);
          }
        }
      }
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (abort.current === controller) setPending(false);
    }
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
        <div className="ask-controls">
          <label
            className="small"
            title="The model may search again and read tickets (up to 4 tool calls)"
          >
            <input
              type="checkbox"
              checked={mode === "agent"}
              onChange={(e) => setMode(e.target.checked ? "agent" : "pipeline")}
              disabled={pending}
            />{" "}
            Let it search further (agent)
          </label>
          <button type="button" onClick={ask} disabled={pending}>
            {pending ? "Thinking…" : suggestion ? "Ask again" : "Suggest a fix"}
          </button>
        </div>
      </div>
      {!suggestion && !pending && !error && (
        <p className="muted">
          Suggests fix steps from similar resolved tickets, with a link to each ticket it used.
        </p>
      )}
      {pending && (
        <ul className="progress small" aria-live="polite">
          {progress.map((line, i) => (
            <li key={i}>{line}</li>
          ))}
          <li className="muted">…</li>
        </ul>
      )}
      {error && <p className="error">Ask AI failed: {error}</p>}
      {suggestion && !pending && (
        <Answer
          s={suggestion}
          copied={copied}
          onCopy={() => copyToWorkNote(suggestion)}
          onFeedback={setSuggestion}
        />
      )}
    </section>
  );
}

type AnswerProps = {
  s: Suggestion;
  copied: boolean;
  onCopy: () => void;
  onFeedback: (s: Suggestion) => void;
};

function Answer({ s, copied, onCopy, onFeedback }: AnswerProps) {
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
        <span className={`pill conf-${answer.confidence}`}>{answer.confidence} confidence</span>{" "}
        {s.cached && (
          <span className="pill cached" title="Nothing it depends on has changed since">
            cached answer
          </span>
        )}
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
        {copied && <span className="muted small">Copied below. Review it, then add it.</span>}
      </div>
      <FeedbackButtons s={s} onChange={onFeedback} />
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
              {src.via && src.via !== "search" && <span className="pill">found by agent</span>}
              {src.cited && <span className="pill">cited</span>}
            </li>
          ))}
        </ul>
      </details>
      {s.tool_calls.length > 0 && (
        <p className="muted small">
          Agent tool calls:{" "}
          {s.tool_calls
            .map((c) => `${c.name}(${Object.values(c.arguments).join(", ")})`)
            .join(" · ")}
        </p>
      )}
      <p className="muted small">
        {s.mode} · {s.llm_calls} model call{s.llm_calls === 1 ? "" : "s"} · {s.model} · prompt{" "}
        {s.prompt_version} · {s.usage.input_tokens.toLocaleString()} in /{" "}
        {s.usage.output_tokens.toLocaleString()} out tokens · ${s.usage.cost_usd.toFixed(4)} ·{" "}
        {(s.timings.total_ms / 1000).toFixed(1)} s (search {s.timings.search_ms} ms)
      </p>
    </div>
  );
}

// 👍 / 👎 and "This fixed it". Saved on the answer, and counted on the admin page.
function FeedbackButtons({ s, onChange }: { s: Suggestion; onChange: (s: Suggestion) => void }) {
  const [saving, startSaving] = useTransition();
  const [failed, setFailed] = useState(false);
  const rating = s.feedback?.rating ?? null;
  const fixed = s.feedback?.fixed_it ?? false;

  function save(next: { rating: Rating | null; fixed_it: boolean }) {
    setFailed(false);
    startSaving(async () => {
      try {
        const updated = await sendFeedback(s.id, next);
        onChange({ ...updated, cached: s.cached });
      } catch {
        setFailed(true);
      }
    });
  }

  return (
    <div className="feedback small" aria-busy={saving}>
      <span className="muted">Was this helpful?</span>
      <button
        type="button"
        aria-pressed={rating === "up"}
        disabled={saving}
        onClick={() => save({ rating: rating === "up" ? null : "up", fixed_it: fixed })}
      >
        👍
      </button>
      <button
        type="button"
        aria-pressed={rating === "down"}
        disabled={saving}
        onClick={() => save({ rating: rating === "down" ? null : "down", fixed_it: fixed })}
      >
        👎
      </button>
      <button
        type="button"
        aria-pressed={fixed}
        disabled={saving}
        onClick={() => save({ rating, fixed_it: !fixed })}
      >
        This fixed it
      </button>
      {failed && <span className="error">Couldn&apos;t save that, try again.</span>}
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
