import { type FormEvent, useState } from "react";
import { api, type Profile } from "./api";
import { ProfileFields, readProfile } from "./ProfileFields";

export function AuthPage({ onDone }: { onDone: (user: Profile) => void }) {
  const [joining, setJoining] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const credentials = { email: data.get("email"), password: data.get("password") };
    const body = joining ? { ...credentials, ...readProfile(e.currentTarget) } : credentials;
    setBusy(true);
    setError("");
    try {
      onDone(await api<Profile>(joining ? "/auth/signup" : "/auth/login", "POST", body));
    } catch (problem) {
      setError((problem as Error).message);
      setBusy(false);
    }
  }

  return (
    <main className="auth">
      <header>
        <p className="brand">Twiggy Genie</p>
        <h1>Say what you feel like eating.</h1>
        <p>
          Genie finds it, keeps to your diet and allergies, and orders only after you say yes.
        </p>
      </header>
      <form onSubmit={submit}>
        <h2>{joining ? "Create your account" : "Log in"}</h2>
        <label>
          Email
          <input name="email" type="email" required autoComplete="email" />
        </label>
        <label>
          Password
          <input
            name="password"
            type="password"
            required
            minLength={joining ? 8 : 1}
            autoComplete={joining ? "new-password" : "current-password"}
          />
        </label>
        {joining && <ProfileFields />}
        {error && <p role="alert" className="error">{error}</p>}
        <button className="primary" disabled={busy}>
          {joining ? "Create account" : "Log in"}
        </button>
        <button type="button" className="link" onClick={() => setJoining(!joining)}>
          {joining ? "I already have an account" : "Create an account instead"}
        </button>
      </form>
    </main>
  );
}
