"use server";

import { redirect } from "next/navigation";

import { ApiError, api, type Token } from "@/lib/api";
import { clearSession, setSession } from "@/lib/session";

export type LoginState = { error: string | null };

// Only same-site paths, so a crafted link can't send someone to another site after login.
function safeNext(value: FormDataEntryValue | null): string {
  const next = String(value ?? "");
  return next.startsWith("/") && !next.startsWith("//") ? next : "/tickets";
}

async function start(token: Token, next: string): Promise<never> {
  await setSession(token.access_token, token.expires_in);
  redirect(next);
}

export async function login(_prev: LoginState, form: FormData): Promise<LoginState> {
  let token: Token;
  try {
    token = await api<Token>("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        username: String(form.get("username") ?? "").trim(),
        password: String(form.get("password") ?? ""),
      }),
    });
  } catch (err) {
    if (err instanceof ApiError) return { error: err.message };
    return { error: "Could not reach the server." };
  }
  return start(token, safeNext(form.get("next")));
}

export async function demoLogin(role: string, form: FormData) {
  let token: Token | null = null;
  try {
    token = await api<Token>(`/auth/demo/${encodeURIComponent(role)}`, { method: "POST" });
  } catch {
    // That demo account has no password set in .env (or demo logins are turned off).
  }
  if (!token) redirect(`/login?demo=${encodeURIComponent(role)}`);
  await start(token, safeNext(form.get("next")));
}

export async function logout() {
  await clearSession();
  redirect("/login");
}
