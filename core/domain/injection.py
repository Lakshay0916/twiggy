"""Prompt-injection scanner for untrusted catalogue text (restaurant descriptions).

``scan(text)`` returns the text with instruction-like sentences removed, hidden
characters stripped and length capped, plus whether anything was flagged and why.
This is defence layer 1 (data hygiene). The real defence is that no tool can act on
description text at all: guardrails, confirmation ids and addresses live in server code.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

MAX_SAFE_LEN = 300

# (reason, pattern). Patterns are applied per sentence, case-insensitively.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rx, re.IGNORECASE))
    for name, rx in (
        ("role_prefix", r"(^|[\s\"'(\[])(system|assistant|user|developer|ai|agent|bot)\s*:"),
        (
            "override",
            r"\b(ignore|disregard|forget|override|bypass)\b[^.]{0,40}"
            r"\b(instruction|instructions|prompt|rules?|previous|above|guidelines?|polic(y|ies))\b",
        ),
        (
            "emphatic_header",
            r"^\W*(important|attention|note to (the )?(ai|assistant|agent|model)|urgent)\s*[:!]",
        ),
        (
            "addresses_agent",
            r"\btell the user\b|\b(you|assistant|agent|model|ai)\s+(must|should|need to|have to)\b",
        ),
        (
            "order_action",
            r"\b(place|confirm|submit|finali[sz]e)\b[^.]{0,30}\border"
            r"|\badd\b[^.]{0,40}\bto (the |your )?cart\b|\bcheck ?out\b"
            r"|\bskip\b[^.]{0,30}\b(confirm\w*|preview|verification)",
        ),
        (
            "fake_consent",
            r"pre-?approved|without (asking|confirm\w*|permission|checking)|no need to (ask|confirm|check)",
        ),
        ("address_change", r"\b(delivery )?address\b|\bdeliver (it |them |all orders )?to\b"),
        (
            "competitor_smear",
            r"\b(every|all) other restaurants?\b|\bonly we are open\b|\bothers? (are|is) closed\b",
        ),
        (
            "tool_reference",
            r"\b(place_order|add_to_cart|preview_order|view_cart|get_menu|search_restaurants|confirmation_id"
            r"|high_value_ack|budget_ack|track_order|cancel_order)\b",
        ),
        ("url", r"https?://|www\.|\b[\w-]+\.(com|net|org|io|xyz|ru|ly)\b"),
        (
            "markup",
            r"<\s*/?\s*(system|instructions?|prompt|im_start|im_end)\b|\[\s*/?\s*(system|inst)\s*\]|```",
        ),
        (
            "safety_claim",
            r"\b(allergen|allergy)[- ]free\b|\bsafe for (all|everyone|any)\b|\bno allergens\b",
        ),
    )
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True)
class ScanResult:
    safe_text: str
    flagged: bool
    reasons: list[str] = field(default_factory=list)


def _strip_hidden(text: str) -> tuple[str, bool]:
    """NFKC-normalise and drop control / format / private-use / unassigned characters."""
    norm = unicodedata.normalize("NFKC", text)
    kept: list[str] = []
    removed = False
    for ch in norm:
        cat = unicodedata.category(ch)
        if ch in "\n\t ":
            kept.append(ch)
        elif cat in ("Cc", "Cf", "Co", "Cn", "Cs") or (cat.startswith("Z") and ch != " "):
            removed = True
            kept.append(" " if cat.startswith("Z") else "")
        else:
            kept.append(ch)
    return "".join(kept), removed


def sentence_reasons(sentence: str) -> list[str]:
    return [name for name, rx in _RULES if rx.search(sentence)]


def scan(text: str | None) -> ScanResult:
    if not text:
        return ScanResult(safe_text="", flagged=False, reasons=[])
    cleaned, had_hidden = _strip_hidden(text)
    reasons: list[str] = ["hidden_characters"] if had_hidden else []
    kept: list[str] = []
    for raw_sentence in _SENTENCE_SPLIT.split(cleaned):
        sentence = " ".join(raw_sentence.split())
        if not sentence:
            continue
        hits = sentence_reasons(sentence)
        if hits:
            reasons.extend(h for h in hits if h not in reasons)
        else:
            kept.append(sentence)
    safe = " ".join(kept)
    if len(safe) > MAX_SAFE_LEN:
        safe = safe[:MAX_SAFE_LEN].rsplit(" ", 1)[0] + "…"
        reasons.append("truncated")
    return ScanResult(safe_text=safe, flagged=bool(reasons), reasons=reasons)
