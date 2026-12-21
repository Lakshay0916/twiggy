import { useEffect, useState } from "react";
import { api, STATUSES, type Order } from "../api";
import { label, timeOf } from "./format";

/** Live status of one order, from the server's SSE stream (the simulator moves it along). */
export default function OrderTracker({ orderId, compact = false }: { orderId: string; compact?: boolean }) {
  const [order, setOrder] = useState<Order | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    setOrder(null);
    setError(null);
    const es = new EventSource(`/api/orders/${orderId}/events`);
    es.addEventListener("status", (e) => setOrder(JSON.parse((e as MessageEvent).data)));
    es.onerror = () => {
      // The stream ends after DELIVERED / CANCELLED; don't let the browser reconnect forever.
      es.close();
      api<Order>(`/api/orders/${orderId}`)
        .then(setOrder)
        .catch((err) => setError((err as Error).message));
    };
    return () => es.close();
  }, [orderId]);

  async function cancel() {
    setCancelling(true);
    try {
      setOrder(await api<Order>(`/api/orders/${orderId}/cancel`, { method: "POST" }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setCancelling(false);
    }
  }

  if (error && !order) return <section className="card tracker error">{error}</section>;
  if (!order) return <section className="card tracker muted">Loading order…</section>;

  const cancelled = order.status === "CANCELLED";
  const reached = new Map(order.timeline.map((t) => [t.status, t.at]));
  const current = STATUSES.indexOf(order.status as (typeof STATUSES)[number]);

  return (
    <section className="card tracker">
      <div className="tracker-head">
        <h3>{order.restaurant_name}</h3>
        <span className="muted small">#{order.order_id.slice(0, 8)}</span>
      </div>
      {!compact && (
        <div className="small">
          {order.items.map((i) => `${i.qty} × ${i.name}`).join(", ")} · <strong>{order.total_display}</strong>
        </div>
      )}
      {cancelled ? (
        <div className="cancelled">Cancelled{reached.get("CANCELLED") && ` at ${timeOf(reached.get("CANCELLED")!)}`}</div>
      ) : (
        <ol className="stepper">
          {STATUSES.map((s, i) => (
            <li key={s} className={i < current ? "done" : i === current ? "now" : ""}>
              <span className="step-dot" />
              <span className="step-label">{label(s)}</span>
              {reached.get(s) && <span className="step-time">{timeOf(reached.get(s)!)}</span>}
            </li>
          ))}
        </ol>
      )}
      {!cancelled && order.status !== "DELIVERED" && order.eta_remaining_min != null && (
        <div className="small muted">About {order.eta_remaining_min} min to go</div>
      )}
      {error && <div className="error small">{error}</div>}
      {order.cancellable && (
        <button className="link danger" disabled={cancelling} onClick={() => void cancel()}>
          Cancel order
        </button>
      )}
    </section>
  );
}
