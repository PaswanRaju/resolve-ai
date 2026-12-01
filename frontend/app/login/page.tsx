import { demoLogin } from "./actions";
import { LoginForm } from "./LoginForm";

type Props = { searchParams: Promise<{ next?: string; expired?: string; demo?: string }> };

const DEMOS = [
  { role: "engineer", text: "Log in as demo engineer", note: "works tickets, uses Ask AI" },
  { role: "requester", text: "Log in as demo requester", note: "opens tickets, sees their own" },
  { role: "admin", text: "Log in as demo admin", note: "also sees feedback and cost stats" },
];

export default async function LoginPage({ searchParams }: Props) {
  const { next = "/tickets", expired, demo } = await searchParams;
  return (
    <main className="container narrow">
      <h1>Log in</h1>
      {expired && <p className="banner">Your login ran out. Please log in again.</p>}
      {demo && (
        <p className="banner">
          The demo {demo} account isn&apos;t set up on this server (its password isn&apos;t set).
        </p>
      )}
      <section className="card">
        <LoginForm next={next} />
      </section>
      <section className="card">
        <h2>Just trying it out?</h2>
        <div className="demo-logins">
          {DEMOS.map((d) => (
            <form key={d.role} action={demoLogin.bind(null, d.role)}>
              <input type="hidden" name="next" value={next} />
              <button type="submit">{d.text}</button>{" "}
              <span className="muted small">{d.note}</span>
            </form>
          ))}
        </div>
      </section>
    </main>
  );
}
