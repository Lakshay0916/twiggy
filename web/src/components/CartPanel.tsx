import type { Cart } from "../api";
import { rupees } from "./format";

export default function CartPanel({ cart, flash }: { cart: Cart | null; flash: boolean }) {
  const empty = !cart || cart.items.length === 0;
  return (
    <section className={`card cart ${flash ? "flash" : ""}`}>
      <h3>Cart</h3>
      {empty ? (
        <p className="muted small">Empty. Genie fills it as you chat.</p>
      ) : (
        <>
          <div className="cart-rest">{cart.restaurant?.name}</div>
          <ul className="lines">
            {cart.items.map((i) => (
              <li key={i.dish_id}>
                <span className={`dot ${i.veg_type}`} title={i.veg_type} />
                <span className="qty">{i.qty} ×</span>
                <span className="name">{i.name}</span>
                <span className="amt">{i.line_total_display}</span>
                {i.added_by && <div className="added-by small">added by {i.added_by}</div>}
                {i.problem && <div className="problem">{i.problem}</div>}
              </li>
            ))}
          </ul>
          <dl className="sums">
            <dt>Items</dt>
            <dd>{rupees(cart.subtotal)}</dd>
            <dt>Delivery</dt>
            <dd>{rupees(cart.delivery_fee)}</dd>
            <dt className="total">Total</dt>
            <dd className="total">{cart.total_display}</dd>
          </dl>
          <div className="small muted">
            {cart.eta_min != null && <>Arrives in about {cart.eta_min} min · </>}GST included
          </div>
          {(cart.constraints.max_total != null || cart.constraints.max_eta_min != null) && (
            <div className="limits">
              {cart.constraints.max_total != null && <span className="chip">≤ {rupees(cart.constraints.max_total)}</span>}
              {cart.constraints.max_eta_min != null && (
                <span className="chip">≤ {cart.constraints.max_eta_min} min</span>
              )}
              {cart.constraints.avoid_allergens.map((a) => (
                <span key={a} className="chip">
                  no {a.replace("_", " ")}
                </span>
              ))}
            </div>
          )}
          {cart.warnings.map((w) => (
            <div key={w} className="warn small">
              ⚠ {w}
            </div>
          ))}
        </>
      )}
    </section>
  );
}
