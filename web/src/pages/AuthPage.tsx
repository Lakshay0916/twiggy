import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api, ALLERGENS, DIETS, type Diet, type Profile } from "../api";
import { label } from "../components/format";

interface Props {
  mode: "login" | "signup";
  onAuthed: (p: Profile) => void;
}

export default function AuthPage({ mode, onAuthed }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [diet, setDiet] = useState<Diet>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { search } = useLocation(); // keeps ?next= (an invite link) when switching forms
  const invited = new URLSearchParams(search).has("next");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = mode === "signup" ? { email, password, diet, allergens } : { email, password };
      const out = await api<{ profile: Profile }>(`/api/auth/${mode}`, { method: "POST", body });
      onAuthed(out.profile); // the signed-in routes take it from here (see App)
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth">
      <form className="card auth-card" onSubmit={submit}>
        <div className="brand big">
          <span className="logo">🧞</span> Twiggy
        </div>
        {invited && <p className="invited">A friend invited you to a group order. Log in or sign up to join.</p>}
        <p className="muted">Tell Genie what you feel like eating. It checks your diet, allergies and budget on every order.</p>
        <label>
          Email
          <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
        </label>
        <label>
          Password
          <input
            type="password"
            required
            minLength={mode === "signup" ? 8 : 1}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {mode === "signup" && (
          <>
            <label>
              Diet
              <select value={diet} onChange={(e) => setDiet(e.target.value as Diet)}>
                {DIETS.map((d) => (
                  <option key={d} value={d}>
                    {label(d)}
                  </option>
                ))}
              </select>
            </label>
            <fieldset>
              <legend>Allergies</legend>
              <div className="chips">
                {ALLERGENS.map((a) => (
                  <button
                    type="button"
                    key={a}
                    className={allergens.includes(a) ? "chip on" : "chip"}
                    onClick={() =>
                      setAllergens((xs) => (xs.includes(a) ? xs.filter((x) => x !== a) : [...xs, a]))
                    }
                  >
                    {label(a)}
                  </button>
                ))}
              </div>
            </fieldset>
          </>
        )}
        {error && <div className="error">{error}</div>}
        <button className="primary" disabled={busy}>
          {mode === "signup" ? "Create account" : "Log in"}
        </button>
        <p className="muted small">
          {mode === "signup" ? (
            <>
              Have an account? <Link to={`/login${search}`}>Log in</Link>
            </>
          ) : (
            <>
              New here? <Link to={`/signup${search}`}>Create an account</Link>
            </>
          )}
        </p>
      </form>
    </div>
  );
}
