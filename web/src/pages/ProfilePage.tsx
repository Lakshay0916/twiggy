import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, ALLERGENS, DIETS, type Diet, type Profile } from "../api";
import { useSession } from "../App";
import { label } from "../components/format";

interface Locality {
  city: string;
  name: string;
  lat: number;
  lng: number;
}

export default function ProfilePage() {
  const { profile, setProfile } = useSession();
  const [params] = useSearchParams();
  const [diet, setDiet] = useState<Diet>(profile.diet);
  const [allergens, setAllergens] = useState<string[]>(profile.allergens);
  const [budget, setBudget] = useState(profile.default_budget?.toString() ?? "");
  const [city, setCity] = useState(profile.address?.city ?? "");
  const [locality, setLocality] = useState(profile.address?.locality ?? "");
  const [line, setLine] = useState(profile.address?.line ?? "");
  const [cities, setCities] = useState<string[]>([]);
  const [localities, setLocalities] = useState<Locality[]>([]);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<string[]>("/api/cities").then(setCities);
  }, []);
  useEffect(() => {
    if (!city) return setLocalities([]);
    api<Locality[]>(`/api/localities?city=${encodeURIComponent(city)}`).then(setLocalities);
  }, [city]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setStatus(null);
    try {
      const amount = budget.trim() === "" ? null : Number(budget);
      const loc = localities.find((l) => l.name === locality);
      const body = {
        diet,
        allergens,
        ...(amount == null ? { clear_budget: true } : { default_budget: amount }),
        ...(city ? { address: { city, locality: loc?.name ?? null, lat: loc?.lat, lng: loc?.lng, line } } : {}),
      };
      setProfile(await api<Profile>("/api/profile", { method: "PUT", body }));
      setStatus({ ok: true, text: "Saved. Genie uses this from your next message." });
    } catch (err) {
      setStatus({ ok: false, text: (err as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page narrow">
      {params.get("welcome") && (
        <div className="banner ok">Welcome! Add where you are so Genie can find restaurants that deliver to you.</div>
      )}
      <h2>Profile</h2>
      <p className="muted">
        These are hard rules. The server applies them to every search, cart and order, whatever Genie or any
        other agent asks for.
      </p>
      <form className="card form" onSubmit={save}>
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
                onClick={() => setAllergens((xs) => (xs.includes(a) ? xs.filter((x) => x !== a) : [...xs, a]))}
              >
                {label(a)}
              </button>
            ))}
          </div>
        </fieldset>
        <label>
          Usual budget per order (₹, optional)
          <input
            type="number"
            min={1}
            step={1}
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            placeholder="No budget"
          />
          <span className="hint">Orders above it need an extra confirmation.</span>
        </label>
        <fieldset>
          <legend>Delivery address</legend>
          <div className="row">
            <label>
              City
              <select
                aria-label="City"
                value={city}
                onChange={(e) => {
                  setCity(e.target.value);
                  setLocality("");
                }}
              >
                <option value="">Choose…</option>
                {cities.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
            <label>
              Area
              <select aria-label="Area" value={locality} onChange={(e) => setLocality(e.target.value)} disabled={!city}>
                <option value="">City centre</option>
                {localities.map((l) => (
                  <option key={l.name}>{l.name}</option>
                ))}
              </select>
            </label>
          </div>
          <label>
            Address line
            <input value={line} onChange={(e) => setLine(e.target.value)} placeholder="Flat, street" maxLength={200} />
          </label>
        </fieldset>
        {status && <div className={status.ok ? "okmsg" : "error"}>{status.text}</div>}
        <button className="primary" disabled={busy}>
          Save
        </button>
      </form>
    </div>
  );
}
