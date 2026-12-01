// Runs before every page request: no session cookie means "go to the login page first".
// It only checks that the cookie exists. Whether the token is valid (and what the user may do)
// is decided by the backend on every API call; an expired token gets a 401 there, and
// lib/api.ts sends the user back here.
import { NextResponse, type NextRequest } from "next/server";

const SESSION_COOKIE = "resolve_session"; // same as lib/session.ts (which is server-only)

export function proxy(request: NextRequest) {
  if (request.cookies.has(SESSION_COOKIE)) return NextResponse.next();
  const login = new URL("/login", request.url);
  login.searchParams.set("next", request.nextUrl.pathname + request.nextUrl.search);
  return NextResponse.redirect(login);
}

export const config = {
  // Everything except the login page, the public home page, API routes (they answer 401
  // themselves) and Next.js's own files.
  matcher: ["/((?!login|api|_next/static|_next/image|favicon.ico|$).*)"],
};
