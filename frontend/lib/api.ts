// Typed helpers for calling the FastAPI backend. Only imported by server code
// (server components and server actions), so BACKEND_URL never reaches the browser.
import "server-only";

export type Priority = "1-critical" | "2-high" | "3-moderate" | "4-low";
export type Status = "new" | "in_progress" | "on_hold" | "resolved" | "closed";

export type WorkNote = { author: string; body: string; created_at: string };

export type Ticket = {
  number: string;
  short_description: string;
  description: string;
  category: string;
  subcategory: string | null;
  configuration_item: string | null;
  source: string;
  priority: Priority;
  caller: string;
  status: Status;
  assignment_group: string | null;
  work_notes: WorkNote[];
  resolution_notes: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
};

export type TicketList = { items: Ticket[]; total: number; limit: number; skip: number };

export type SearchMode = "hybrid" | "vector" | "keyword";
export const SEARCH_MODES: SearchMode[] = ["hybrid", "vector", "keyword"];

export type SearchHit = {
  number: string;
  short_description: string;
  category: string;
  configuration_item: string | null;
  status: Status;
  resolution_notes: string | null;
  resolved_at: string | null;
  score: number;
  cosine: number | null;
  found_by: ("vector" | "keyword")[];
  vector_rank: number | null;
  keyword_rank: number | null;
};

export type SearchResults = { mode: SearchMode; hits: SearchHit[] };

// Ask AI (step 5). Mirrors backend/app/ai/schemas.py.
export type Confidence = "high" | "medium" | "low";
export type AnswerStep = { text: string; citations: string[] };
export type AIAnswer = {
  summary: string;
  steps: AnswerStep[];
  confidence: Confidence;
  no_good_match: boolean;
};
export type Source = {
  number: string;
  short_description: string;
  status: Status;
  cosine: number | null;
  rrf_score: number | null;
  cited: boolean;
  via: "search" | "search_tickets" | "get_ticket";
};
export type AskMode = "pipeline" | "agent";
export type ToolCallLog = {
  name: string;
  arguments: Record<string, unknown>;
  result_count: number | null;
  is_error: boolean;
  ms: number;
};
export type Suggestion = {
  id: string;
  ticket_number: string;
  answer: AIAnswer;
  sources: Source[];
  best_cosine: number | null;
  weak_match: boolean;
  removed_citations: string[];
  warnings: string[];
  model: string;
  prompt_version: string;
  usage: { input_tokens: number; output_tokens: number; cost_usd: number };
  timings: { search_ms: number; llm_ms: number; total_ms: number };
  mode: AskMode;
  tool_calls: ToolCallLog[];
  llm_calls: number;
  created_at: string;
};
export type SuggestionList = { items: Suggestion[] };

export const PRIORITIES: Priority[] = ["1-critical", "2-high", "3-moderate", "4-low"];
export const STATUSES: Status[] = ["new", "in_progress", "on_hold", "resolved", "closed"];

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";
const BASE = BACKEND_URL;

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
    cache: "no-store",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : res.statusText;
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export function label(value: string): string {
  return value.replace(/^\d-/, "").replace("_", " ");
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

export function snippet(text: string | null, max = 180): string {
  if (!text) return "";
  return text.length <= max ? text : `${text.slice(0, max).trimEnd()}…`;
}
