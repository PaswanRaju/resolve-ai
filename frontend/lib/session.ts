// The login session: the backend's token, kept in an httpOnly cookie.
//
// httpOnly means JavaScript in the browser can't read the cookie, so an XSS bug can't steal
// it. Only this Next.js server reads it, and forwards it to FastAPI as a Bearer token.
import "server-only";

import { cookies } from "next/headers";

export const SESSION_COOKIE = "resolve_session";

export type Role = "requester" | "engineer" | "admin";
export type Session = { username: string; role: Role; exp: number };

export async function getToken(): Promise<string | null> {
  return (await cookies()).get(SESSION_COOKIE)?.value ?? null;
}

// Reads who is logged in from the token, to choose what to *show* (menus, buttons).
// It doesn't check the signature: that isn't needed here, because the backend checks the token
// on every request and refuses anything a role may not do. Hiding a button is only for comfort.
export async function getSession(): Promise<Session | null> {
  const token = await getToken();
  const payload = token?.split(".")[1];
  if (!payload) return null;
  try {
    const claims = JSON.parse(Buffer.from(payload, "base64url").toString("utf8"));
    if (typeof claims.exp !== "number" || claims.exp * 1000 < Date.now()) return null;
    return { username: String(claims.sub), role: claims.role as Role, exp: claims.exp };
  } catch {
    return null;
  }
}

export function isStaff(session: Session | null): boolean {
  return session?.role === "engineer" || session?.role === "admin";
}

export async function setSession(token: string, maxAgeSeconds: number) {
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true,
    // Sent only over HTTPS in production. Browsers make an exception for http://localhost.
    secure: process.env.NODE_ENV === "production" && process.env.COOKIE_SECURE !== "false",
    // Not sent when another site posts a form to us: blocks cross-site request forgery.
    sameSite: "lax",
    path: "/",
    maxAge: maxAgeSeconds,
  });
}

export async function clearSession() {
  (await cookies()).delete(SESSION_COOKIE);
}
