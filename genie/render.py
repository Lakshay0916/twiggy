"""Messages Genie writes from tool data, in code: the preview, the second confirmation and
the order receipt. Totals and acks shown to the user never come from the model."""

from __future__ import annotations

import re
from typing import Any

HIGH_VALUE = "high_value"
BUDGET = "budget"


def rupees(v: float | int | None) -> str:
    if v is None:
        return "?"
    return f"₹{v:,.0f}" if float(v).is_integer() else f"₹{v:,.2f}"


def acks_needed(preview: dict[str, Any]) -> list[str]:
    out = []
    if preview.get("requires_high_value_ack"):
        out.append(HIGH_VALUE)
    if preview.get("requires_budget_ack"):
        out.append(BUDGET)
    return out


def _ack_lines(preview: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    lines = []
    if preview.get("requires_high_value_ack"):
        lines.append(f"This order is above ₹2,000 ({preview['total_display']}). Are you sure?")
    if preview.get("requires_budget_ack"):
        budget = profile.get("default_budget")
        over = f"{rupees(preview['total'] - budget)} over" if budget else "over"
        lines.append(f"This is {over} your usual budget of {rupees(budget)}.")
    return lines


def preview_message(preview: dict[str, Any], profile: dict[str, Any]) -> str:
    items = "\n".join(
        f"• {i['qty']} × {i['name']}: {i['line_total_display']}" for i in preview.get("items") or []
    )
    eta = f" · arrives in about {preview['eta_min']} min" if preview.get("eta_min") is not None else ""
    addr = preview.get("delivery_address") or {}
    where = f" · to {addr.get('line') or addr.get('city')}" if addr else ""
    lines = [
        f"Here's your order from {preview['restaurant']['name']}:",
        items,
        f"Total {preview['total_display']}{eta}{where}",
    ]
    lines += [f"⚠ {w}" for w in preview.get("warnings") or []]
    acks = _ack_lines(preview, profile)
    lines += acks
    if acks:
        lines.append("Reply **yes** to continue; I'll ask you to confirm once more before placing it.")
    else:
        lines.append("Reply **yes** to place this order, or tell me what to change.")
    return "\n".join(lines)


_MINUTES = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|\s)?(?:min\b|mins\b|minutes?\b)", re.I)
_RUPEES = re.compile(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)", re.I)


def _num(s: str) -> float:
    return float(s.replace(",", ""))


_ECHO = re.compile(
    r"(here'?s your order from|here is your order from|^\s*total ₹|reply \*\*yes\*\*|^\s*•)",
    re.I | re.M,
)


def strip_echo(lead: str) -> str:
    """The model's text up to where it starts copying the summary's own format ("Here's your
    order from…", "• 1 x …", "Total ₹…", "Reply **yes**…"). Genie writes the summary itself,
    from ``preview_order``; a copy would show twice and could disagree with it."""
    m = _ECHO.search(lead)
    return (lead[: m.start()] if m else lead).strip()


def contradicts(text: str, preview: dict[str, Any], known: dict[str, Any]) -> bool:
    """True if the model's text states a time or an amount that is neither in the summary nor
    one of the user's own limits (``known``: max_total, max_eta_min, default_budget). The
    summary below it is the truth; a lead that disagrees with it is dropped (F12)."""
    minutes = {preview.get("eta_min"), known.get("max_eta_min")}
    amounts = {preview.get(k) for k in ("total", "subtotal", "delivery_fee", "gst_included")}
    amounts |= {i.get(k) for i in preview.get("items") or [] for k in ("line_total", "unit_price")}
    amounts |= {known.get("max_total"), known.get("max_total_rupees"), known.get("default_budget")}
    ok_min = {float(m) for m in minutes if m is not None}
    ok_amt = {float(a) for a in amounts if a is not None}
    return any(_num(m) not in ok_min for m in _MINUTES.findall(text)) or any(
        _num(a) not in ok_amt for a in _RUPEES.findall(text)
    )


def second_ask_message(preview: dict[str, Any], profile: dict[str, Any]) -> str:
    return (
        "Just to be sure: "
        + " ".join(_ack_lines(preview, profile)).replace(" Are you sure?", "")
        + " Reply **yes** again to place it, or tell me what to change."
    )


def placed_message(order: dict[str, Any]) -> str:
    items = ", ".join(f"{i['qty']} × {i['name']}" for i in order.get("items") or [])
    return (
        f"Order placed ✅ {items} from {order['restaurant_name']}, {order['total_display']}. "
        f"It should arrive in about {order['eta_min']} min. "
        f"(order {str(order['order_id'])[:8]}; you can cancel until the restaurant starts preparing it)"
    )


STALE_REASONS = {
    "CONFIRMATION_EXPIRED": "it expired after a few minutes, so prices and times are rechecked",
    "CONFIRMATION_USED": "it was already used",
    "CART_CHANGED": "your cart changed since I showed it",
}


def stale_message(error: dict[str, Any]) -> str:
    """The confirmation summary can't be used any more: say why in the user's terms. (The
    server's suggestion is addressed to the agent, "Call preview_order again...", so it
    never goes to the user here.)"""
    reason = STALE_REASONS.get(str(error.get("code")), "it's no longer valid")
    return f"I couldn't use that summary ({reason}). Here's a fresh one."


def error_message(error: dict[str, Any]) -> str:
    msg = str(error.get("message") or "That didn't work.")
    if error.get("suggestion"):
        msg += f" {error['suggestion']}"
    return msg


def limit_offer_message(total: float | None, limit: float | None) -> str:
    """An edit broke the user's ₹ limit: offer the exact total, or ask for a new limit."""
    cap = f"your {rupees(limit)} limit" if limit else "your limit"
    if total is None:
        return (
            f'That would go over {cap}. Tell me a new limit (for example "up to ₹600"), '
            "or say **keep it** to keep your order as it is."
        )
    return (
        f"That would bring your order to {rupees(total)}, over {cap}. "
        f"Should I raise the limit to {rupees(total)}? Reply **yes** to raise it (you'll see the new "
        "summary before anything is ordered), or say **keep it** to keep your order as it is."
    )


# ------------------------------------------------------------------ usuals


def usual_line(usual: dict[str, Any]) -> str:
    """The usual in one line: quantities and dishes, the restaurant, today's total."""
    items = [f"{i['qty']} × {i['name']}" for i in usual.get("items") or []]
    what = ", ".join(items[:-1]) + f" and {items[-1]}" if len(items) > 1 else "".join(items)
    return f"{what} from {usual.get('restaurant_name')} ({usual.get('total_display')})"


def usual_choice_message(usuals: list[dict[str, Any]]) -> str:
    lines = "\n".join(f"{n}. {usual_line(u)}" for n, u in enumerate(usuals, 1))
    return f"You have a few usuals:\n{lines}\nWhich one would you like? Say the number."


def no_usual_message(skipped: list[dict[str, Any]]) -> str:
    """No usual can be ordered now. Say why for the top one, without offering it."""
    if not skipped:
        return (
            "I don't have a usual for you yet: once the same order has been delivered to you twice, "
            "I'll remember it. What would you like today?"
        )
    s = skipped[0]
    return (
        f"Your usual from {s.get('restaurant_name')} ({', '.join(s.get('dish_names') or [])}) can't be "
        f"ordered right now: {s.get('reason')}. What would you like instead?"
    )
