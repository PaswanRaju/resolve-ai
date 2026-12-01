"use server";

// Server actions: functions the forms call. They run on the Next.js server,
// call the backend, then refresh or redirect the page.
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import { api, type Rating, type Suggestion, type Ticket } from "@/lib/api";
import { getSession } from "@/lib/session";

function text(form: FormData, key: string): string {
  return String(form.get(key) ?? "").trim();
}

export async function createTicket(form: FormData) {
  // Requesters always open tickets for themselves (the backend enforces it too).
  const session = await getSession();
  const ticket = await api<Ticket>("/tickets", {
    method: "POST",
    body: JSON.stringify({
      short_description: text(form, "short_description"),
      description: text(form, "description"),
      category: text(form, "category") || "general",
      priority: text(form, "priority"),
      caller: text(form, "caller") || session?.username,
    }),
  });
  redirect(`/tickets/${ticket.number}`);
}

export async function updateTicket(number: string, form: FormData) {
  await api<Ticket>(`/tickets/${number}`, {
    method: "PATCH",
    body: JSON.stringify({
      status: text(form, "status"),
      priority: text(form, "priority"),
      assignment_group: text(form, "assignment_group") || null,
    }),
  });
  revalidatePath(`/tickets/${number}`);
}

export async function addWorkNote(number: string, form: FormData) {
  await api<Ticket>(`/tickets/${number}/work-notes`, {
    method: "POST",
    // The author is whoever is logged in: the backend takes it from the token.
    body: JSON.stringify({ body: text(form, "body") }),
  });
  revalidatePath(`/tickets/${number}`);
}

export async function resolveTicket(number: string, form: FormData) {
  await api<Ticket>(`/tickets/${number}/resolve`, {
    method: "POST",
    body: JSON.stringify({ resolution_notes: text(form, "resolution_notes") }),
  });
  revalidatePath(`/tickets/${number}`);
}

// 👍 / 👎 / "this fixed it" on an Ask AI answer. Returns the updated answer for the panel.
export async function sendFeedback(
  id: string,
  feedback: { rating: Rating | null; fixed_it: boolean },
): Promise<Suggestion> {
  return api<Suggestion>(`/suggestions/${id}/feedback`, {
    method: "POST",
    body: JSON.stringify(feedback),
  });
}
