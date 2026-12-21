import type { Preview } from "../api";
import { label, rupees } from "./format";

interface Props {
  preview: Preview;
  acks: string[];
  busy: boolean;
  onConfirm: () => void;
  onDecline: () => void;
  onEdit: () => void;
}

/** The exact order Genie would place, from the server's preview. "Confirm" sends a plain
 * "yes" through the same gate a typed yes goes through: the button can't place anything a
 * typed message couldn't. */
export default function PreviewCard({ preview, acks, busy, onConfirm, onDecline, onEdit }: Props) {
  const addr = preview.delivery_address;
  return (
    <div className="card preview">
      <div className="preview-head">
        <span className="tag">Order summary · not placed yet</span>
        <h3>{preview.restaurant.name}</h3>
      </div>
      <ul className="lines">
        {preview.items.map((i) => (
          <li key={i.dish_id}>
            <span className={`dot ${i.veg_type}`} />
            <span className="qty">{i.qty} ×</span>
            <span className="name">{i.name}</span>
            <span className="amt">{i.line_total_display}</span>
          </li>
        ))}
      </ul>
      <dl className="sums">
        <dt>Items</dt>
        <dd>{rupees(preview.subtotal)}</dd>
        <dt>Delivery</dt>
        <dd>{rupees(preview.delivery_fee)}</dd>
        <dt className="total">Total</dt>
        <dd className="total">{preview.total_display}</dd>
      </dl>
      <div className="small muted">
        {preview.eta_min != null && <>Arrives in about {preview.eta_min} min · </>}
        to {addr.line || addr.locality || addr.city}
      </div>
      {preview.warnings.map((w) => (
        <div key={w} className="warn small">
          ⚠ {w}
        </div>
      ))}
      {acks.length > 0 && (
        <div className="acks">
          {acks.map((a) => (
            <div key={a}>⚠ {label(a)}: Genie will ask you to confirm twice.</div>
          ))}
        </div>
      )}
      <div className="actions">
        <button className="primary" disabled={busy} onClick={onConfirm}>
          Confirm · {preview.total_display}
        </button>
        <button disabled={busy} onClick={onEdit}>
          Change something
        </button>
        <button className="link" disabled={busy} onClick={onDecline}>
          Don't order
        </button>
      </div>
    </div>
  );
}
