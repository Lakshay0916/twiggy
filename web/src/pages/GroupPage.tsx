import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, watchGroup, type Group, type GroupMenu } from "../api";

/** /group/:token, the invite link: join, then go to the group's page. */
export function JoinGroup() {
  const { token = "" } = useParams();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let stale = false;
    api<Group>("/api/groups/join", { method: "POST", body: { token } }).then(
      (g) => !stale && navigate(`/groups/${g.id}`, { replace: true }),
      (e) => !stale && setError((e as Error).message),
    );
    return () => {
      stale = true;
    };
  }, [token, navigate]);

  return (
    <div className="page narrow">
      <section className="card">
        {error ? (
          <>
            <h2>Can't join this group order</h2>
            <p>{error}</p>
            <p className="small muted">Ask whoever shared it for a new link.</p>
            <Link to="/">Go to chat</Link>
          </>
        ) : (
          <p className="muted">Joining the group order…</p>
        )}
      </section>
    </div>
  );
}

const CLOSED: Record<string, (owner: string) => string> = {
  placed: (o) => `${o} placed the order. Enjoy your meal!`,
  ended: (o) => `${o} ended the group order.`,
  expired: () => "This group order has expired.",
};

/** /groups/:groupId: the shared cart, live, and the dishes you can add. */
export default function GroupPage() {
  const { groupId = "" } = useParams();
  const [group, setGroup] = useState<Group | null>(null);
  const [menu, setMenu] = useState<GroupMenu | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    api<GroupMenu>(`/api/groups/${groupId}/menu`).then(setMenu, () => undefined);
    // the stream's first event is the group as it is now
    const stop = watchGroup(groupId, setGroup);
    api<Group>(`/api/groups/${groupId}`).then(setGroup, (e) => setGone((e as Error).message));
    return stop;
  }, [groupId]);

  async function change(dishId: string, how: "add" | number) {
    setBusy(dishId);
    setError(null);
    try {
      const g =
        how === "add"
          ? await api<Group>(`/api/groups/${groupId}/items`, { method: "POST", body: { dish_id: dishId, qty: 1 } })
          : how === 0
            ? await api<Group>(`/api/groups/${groupId}/items/${dishId}`, { method: "DELETE" })
            : await api<Group>(`/api/groups/${groupId}/items/${dishId}`, { method: "PATCH", body: { qty: how } });
      setGroup(g);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  if (gone)
    return (
      <div className="page narrow">
        <section className="card">
          <h2>Group order not found</h2>
          <p className="muted">{gone}</p>
          <Link to="/">Go to chat</Link>
        </section>
      </div>
    );
  if (!group) return <div className="page narrow muted">Loading…</div>;

  const open = group.status === "open";
  const inCart = new Set(group.items.map((i) => i.dish_id));
  return (
    <div className="page group-page">
      <header className="group-head">
        <h2>
          {group.is_owner ? "Your" : `${group.owner}'s`} group order · {group.restaurant_name}
        </h2>
        <p className="muted small">
          {group.is_owner
            ? "Friends add dishes here. Place the order from the chat when everyone's done."
            : `Add what you'd like. ${group.owner} places the order, and every dish has to fit their diet and allergies as well as yours.`}
        </p>
      </header>
      {!open && <div className="banner">{CLOSED[group.status]?.(group.owner)}</div>}
      {!group.restaurant_open && open && <div className="warn small">⚠ {group.restaurant_name} is closed right now.</div>}

      <div className="group-grid">
        <section className="card">
          <h3>Menu</h3>
          {menu && menu.hidden_count > 0 && (
            <p className="small muted">
              {menu.hidden_count} dish{menu.hidden_count === 1 ? " is" : "es are"} hidden because they don't fit
              everyone.
            </p>
          )}
          {error && <div className="error small" role="alert">{error}</div>}
          <ul className="menu">
            {(menu?.dishes ?? []).map((d) => (
              <li key={d.id}>
                <span className={`dot ${d.veg_type}`} title={d.veg_type} />
                <span className="name">{d.name}</span>
                <span className="amt">{d.price_display}</span>
                <button
                  onClick={() => void change(d.id, "add")}
                  disabled={!open || busy !== null || inCart.has(d.id)}
                  aria-label={`Add ${d.name}`}
                >
                  {inCart.has(d.id) ? "In cart" : "Add"}
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className="card cart">
          <h3>Group cart</h3>
          {group.items.length === 0 ? (
            <p className="small muted">{open ? "Nothing yet." : "—"}</p>
          ) : (
            <ul className="lines group-lines">
              {group.items.map((i) => (
                <li key={i.dish_id}>
                  <span className="qty">{i.qty} ×</span>
                  <span className="name">{i.name}</span>
                  <span className="amt">{i.line_total_display}</span>
                  <div className="added-by small">
                    {i.mine ? "you" : i.added_by}
                    {open && (i.mine || group.is_owner) && (
                      <span className="steppers">
                        <button
                          onClick={() => void change(i.dish_id, i.qty - 1)}
                          disabled={busy !== null}
                          aria-label={`One less ${i.name}`}
                        >
                          −
                        </button>
                        <button
                          onClick={() => void change(i.dish_id, i.qty + 1)}
                          disabled={busy !== null || i.qty >= 20}
                          aria-label={`One more ${i.name}`}
                        >
                          +
                        </button>
                      </span>
                    )}
                  </div>
                  {i.problem && <div className="problem">{i.problem}</div>}
                </li>
              ))}
            </ul>
          )}
          {group.items.length > 0 && (
            <dl className="sums">
              <dt className="total">Total so far</dt>
              <dd className="total">{group.total_display}</dd>
            </dl>
          )}
          <div className="members small muted">
            With {group.is_owner ? "you" : group.owner}
            {group.members.length > 0 && `, ${group.members.join(", ")}`}
          </div>
        </section>
      </div>
    </div>
  );
}
