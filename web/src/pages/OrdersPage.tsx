import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Order } from "../api";
import { label } from "../components/format";
import OrderTracker from "../components/OrderTracker";

export default function OrdersPage() {
  const { orderId } = useParams();
  const [orders, setOrders] = useState<Order[] | null>(null);

  useEffect(() => {
    api<Order[]>("/api/orders").then(setOrders);
  }, [orderId]);

  const selected = orderId ?? orders?.[0]?.order_id;

  return (
    <div className="page orders">
      <div>
        <h2>Orders</h2>
        {orders === null ? (
          <p className="muted">Loading…</p>
        ) : orders.length === 0 ? (
          <p className="muted">
            No orders yet. <Link to="/">Ask Genie</Link>.
          </p>
        ) : (
          <ul className="order-list">
            {orders.map((o) => (
              <li key={o.order_id} className={o.order_id === selected ? "on" : ""}>
                <Link to={`/orders/${o.order_id}`}>
                  <strong>{o.restaurant_name}</strong>
                  <span className="muted small">
                    {new Date(o.placed_at).toLocaleString()} · {o.total_display}
                  </span>
                  <span className={`status s-${o.status}`}>{label(o.status)}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div>{selected && <OrderTracker key={selected} orderId={selected} />}</div>
    </div>
  );
}
