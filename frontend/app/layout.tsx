import type { Metadata } from "next";
import Link from "next/link";

import { getSession, isStaff } from "@/lib/session";

import { logout } from "./login/actions";
import "./globals.css";

export const metadata: Metadata = {
  title: "Resolve AI",
  description: "AI copilot for IT support tickets",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const session = await getSession();
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link href="/" className="brand">
            Resolve AI
          </Link>
          {session && (
            <nav>
              <Link href="/tickets">{isStaff(session) ? "Tickets" : "My tickets"}</Link>
              <Link href="/tickets/new">New ticket</Link>
              {isStaff(session) && <Link href="/search">Search</Link>}
              {session.role === "admin" && <Link href="/admin">Admin</Link>}
            </nav>
          )}
          <div className="who small">
            {session ? (
              <form action={logout}>
                <span className="muted">
                  {session.username} ({session.role})
                </span>{" "}
                <button type="submit" className="link-button">
                  Log out
                </button>
              </form>
            ) : (
              <Link href="/login">Log in</Link>
            )}
          </div>
        </header>
        {children}
      </body>
    </html>
  );
}
