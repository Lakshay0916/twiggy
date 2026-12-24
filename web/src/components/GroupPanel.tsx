import { useEffect, useState } from "react";
import { api, watchGroup, type Cart, type Group } from "../api";

const ENDED: Record<string, string> = {
  placed: "Group order placed.",
  ended: "You ended the group order. Friends' items are still in your cart.",
  expired: "The group link expired. Friends' items are still in your cart.",
};

/** The owner's side of a group order: share the cart, see who joined, end it. Friends' changes
 * arrive live, and the cart is re-read so they show up in the cart panel too. */
export default function GroupPanel({ cart, onCart }: { cart: Cart | null; onCart: (c: Cart) => void }) {
  const [group, setGroup] = useState<Group | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    api<Group | null>("/api/groups/current").then(setGroup, () => undefined);
  }, []);

  const groupId = group?.status === "open" ? group.id : null;
  useEffect(() => {
    if (!groupId) return;
    let first = true;
    return watchGroup(groupId, (g) => {
      setGroup(g);
      if (!first) api<Cart>("/api/cart").then(onCart, () => undefined);
      first = false;
    });
  }, [groupId, onCart]);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      setGroup(await api<Group>("/api/groups", { method: "POST", body: {} }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function end() {
    if (!group) return;
    setBusy(true);
    try {
      setGroup(await api<Group>(`/api/groups/${group.id}`, { method: "DELETE" }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    if (!group?.invite_url) return;
    await navigator.clipboard.writeText(group.invite_url).catch(() => undefined);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  if (!group || group.status !== "open") {
    if (!cart?.items.length && !group) return null;
    return (
      <section className="card group">
        <h3>Order with friends</h3>
        {group && <p className="small muted">{ENDED[group.status]}</p>}
        {cart?.items.length ? (
          <>
            <p className="small muted">
              Share a link: friends add their own dishes from {cart.restaurant?.name}. Their picks have to fit
              your diet and allergies too, and only you can place the order.
            </p>
            <button className="primary" onClick={() => void start()} disabled={busy}>
              Share cart
            </button>
          </>
        ) : null}
        {error && <div className="error small">{error}</div>}
      </section>
    );
  }

  const until = new Date(group.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return (
    <section className="card group">
      <h3>Group order</h3>
      <div className="invite">
        <input readOnly value={group.invite_url ?? ""} onFocus={(e) => e.currentTarget.select()} aria-label="Invite link" />
        <button onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>
      </div>
      <p className="small muted">The link works until {until}. Confirm in the chat when everyone has added.</p>
      <div className="members">
        {group.members.length === 0 ? (
          <span className="small muted">No one has joined yet.</span>
        ) : (
          group.members.map((m) => (
            <span key={m} className="chip">
              {m}
            </span>
          ))
        )}
      </div>
      <button className="link" onClick={() => void end()} disabled={busy}>
        End group order
      </button>
      {error && <div className="error small">{error}</div>}
    </section>
  );
}
