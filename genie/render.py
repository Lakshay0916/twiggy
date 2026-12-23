"""Messages Genie writes from tool data, in code: the preview, the second confirmation and
the order receipt. Totals and acks shown to the user never come from the model."""

from __future__ import annotations

import re
from typing import Any

from genie.i18n import t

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


def _ack_lines(preview: dict[str, Any], profile: dict[str, Any], lang: str = "en") -> list[str]:
    lines = []
    if preview.get("requires_high_value_ack"):
        lines.append(t(lang, "ack_high_value", total=preview["total_display"]))
    if preview.get("requires_budget_ack"):
        budget = profile.get("default_budget")
        if budget:
            lines.append(t(lang, "ack_budget", over=rupees(preview["total"] - budget), budget=rupees(budget)))
        else:
            lines.append(t(lang, "ack_budget_unknown", budget=rupees(budget)))
    return lines


def preview_message(preview: dict[str, Any], profile: dict[str, Any], lang: str = "en") -> str:
    items = "\n".join(
        f"• {i['qty']} × {i['name']}: {i['line_total_display']}" for i in preview.get("items") or []
    )
    eta = t(lang, "summary_eta", eta=preview["eta_min"]) if preview.get("eta_min") is not None else ""
    addr = preview.get("delivery_address") or {}
    where = t(lang, "summary_to", where=addr.get("line") or addr.get("city")) if addr else ""
    lines = [
        t(lang, "summary_head", restaurant=preview["restaurant"]["name"]),
        items,
        t(lang, "summary_total", total=preview["total_display"], eta=eta, where=where),
    ]
    lines += [f"⚠ {w}" for w in preview.get("warnings") or []]
    acks = _ack_lines(preview, profile, lang)
    lines += acks
    lines.append(t(lang, "reply_yes_twice" if acks else "reply_yes"))
    return "\n".join(lines)


_MINUTES = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|\s)?(?:min\b|mins\b|minutes?\b)", re.I)
_RUPEES = re.compile(r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)", re.I)


def _num(s: str) -> float:
    return float(s.replace(",", ""))


_ECHO = re.compile(
    r"(here'?s your order from|here is your order from|^[^\n]*se aapka order:|^\s*total ₹|reply \*\*yes\*\*"
    r"|\*\*haan\*\* bolo|^\s*•)",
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


def second_ask_message(preview: dict[str, Any], profile: dict[str, Any], lang: str = "en") -> str:
    why = " ".join(_ack_lines(preview, profile, lang)).replace(" Are you sure?", "").replace(" Pakka?", "")
    return t(lang, "second_ask", why=why)


def placed_message(order: dict[str, Any], lang: str = "en") -> str:
    items = ", ".join(f"{i['qty']} × {i['name']}" for i in order.get("items") or [])
    return t(
        lang,
        "placed",
        items=items,
        restaurant=order["restaurant_name"],
        total=order["total_display"],
        eta=order["eta_min"],
        order=str(order["order_id"])[:8],
    )


STALE_CODES = ("CONFIRMATION_EXPIRED", "CONFIRMATION_USED", "CART_CHANGED")


def stale_message(error: dict[str, Any], lang: str = "en") -> str:
    """The confirmation summary can't be used any more: say why in the user's terms. (The
    server's suggestion is addressed to the agent, "Call preview_order again...", so it
    never goes to the user here.)"""
    code = str(error.get("code"))
    reason = t(lang, f"stale_{code}" if code in STALE_CODES else "stale_other")
    return t(lang, "stale", reason=reason)


def error_message(error: dict[str, Any]) -> str:
    msg = str(error.get("message") or "That didn't work.")
    if error.get("suggestion"):
        msg += f" {error['suggestion']}"
    return msg


def limit_offer_message(total: float | None, limit: float | None, lang: str = "en") -> str:
    """An edit broke the user's ₹ limit: offer the exact total, or ask for a new limit."""
    cap = t(lang, "limit_cap", limit=rupees(limit)) if limit else t(lang, "limit_cap_unknown")
    if total is None:
        return t(lang, "limit_offer_no_total", cap=cap)
    return t(lang, "limit_offer", total=rupees(total), cap=cap)


# ------------------------------------------------------------------ usuals


def usual_line(usual: dict[str, Any], lang: str = "en") -> str:
    """The usual in one line: quantities and dishes, the restaurant, today's total."""
    items = [f"{i['qty']} × {i['name']}" for i in usual.get("items") or []]
    joiner = t(lang, "and")
    what = ", ".join(items[:-1]) + f" {joiner} {items[-1]}" if len(items) > 1 else "".join(items)
    name, total = usual.get("restaurant_name"), usual.get("total_display")
    return t(lang, "usual_line", items=what, restaurant=name, total=total)


def suggestion_line(data: dict[str, Any], lang: str = "en") -> str | None:
    """The top suggestion (get_suggestions) as one line: "Raining in Bengaluru, fancy some hot
    Medu Vada from Dosa Junction 7?". None when there's nothing to suggest."""
    items = data.get("suggestions") or []
    if not items:
        return None
    top, weather = items[0], data.get("weather") or {}
    values = {
        "city": data.get("city", ""),
        "dish": top["dish"]["name"],
        "restaurant": top["restaurant_name"],
        "temp": f"{weather.get('temperature_c', 0):g}",
    }
    condition = weather.get("condition")
    if condition in ("rain", "cold", "hot"):
        return t(lang, f"sugg_{condition}", **values)
    meal = data.get("meal", "")
    if meal == "late_night":
        return t(lang, "sugg_late_night", **values)
    return t(lang, "sugg_meal", meal=t(lang, f"meal_{meal}"), **values)


def usual_choice_message(usuals: list[dict[str, Any]], lang: str = "en") -> str:
    lines = "\n".join(f"{n}. {usual_line(u, lang)}" for n, u in enumerate(usuals, 1))
    return t(lang, "usual_choice", lines=lines)


def no_usual_message(skipped: list[dict[str, Any]], lang: str = "en") -> str:
    """No usual can be ordered now. Say why for the top one, without offering it."""
    if not skipped:
        return t(lang, "no_usual_yet")
    s = skipped[0]
    return t(
        lang,
        "usual_unavailable",
        restaurant=s.get("restaurant_name"),
        dishes=", ".join(s.get("dish_names") or []),
        reason=s.get("reason"),
    )
