"""The confirmation gate's classifier: plain allow-lists, no model.

Only a whole message that is a known "yes" places an order. "sure maybe", "yes but make it
two" or "I guess" are not a yes: the gate asks again or treats them as an edit. A model's
reading of the message never turns into a yes on its own.
"""

from __future__ import annotations

import re
from enum import StrEnum


class Reply(StrEnum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


YES_PHRASES = frozenset(
    {
        # English
        "yes", "y", "yeah", "yea", "yep", "yup", "ya", "yes please", "yes place it",
        "ok", "okay", "ok place it", "okay place it", "sure", "sure place it",
        "confirm", "confirmed", "i confirm", "place it", "place the order", "place order",
        "go ahead", "go for it", "do it", "order it", "sounds good", "looks good", "perfect",
        "yes go ahead", "yes confirm", "yes do it", "yes order it", "yes thats right", "correct",
        # Hindi / Hinglish
        "haan", "han", "ha", "haa", "haan ji", "ji haan", "ji", "haan kar do", "kar do",
        "theek hai", "thik hai", "theek h", "thik h", "haan theek hai", "chalega", "done",
        "haan order kar do", "order kar do", "haan place kar do", "place kar do",
        "haan bhai", "ha bhai", "haan yaar", "haan ji kar do", "ji kar do", "haan kar dijiye",
        "kar dijiye", "kar dena", "haan kar dena", "bilkul", "haan bilkul", "pakka", "haan pakka",
        "theek hai kar do", "thik hai kar do", "ok kar do", "okay kar do", "haan chalega",
        "sahi hai", "haan sahi hai", "manga do", "mangwa do", "haan mangwa do", "haan bhej do",
        "bhej do", "accha kar do", "acha kar do", "haan theek hai kar do",
    }
)  # fmt: skip

NO_PHRASES = frozenset(
    {
        "no", "n", "nope", "nah", "no thanks", "no thank you", "dont", "do not", "don't",
        "cancel", "cancel it", "stop", "not now", "never mind", "nevermind", "leave it",
        "dont place it", "don't place it", "do not place it", "no dont", "no don't",
        "nahi", "nahin", "na", "mat karo", "rehne do", "nahi chahiye", "cancel karo",
        "nahi yaar", "nahi bhai", "mat", "mat karna", "ruko", "ruk jao", "abhi nahi", "nahi karna",
        "order mat karo", "nahi chahiye yaar", "rehne de", "chhodo", "chhod do",
    }
)  # fmt: skip

_STRIP = re.compile(r"[^\w\s']+")  # punctuation and emoji


def normalize(text: str) -> str:
    t = _STRIP.sub(" ", text.lower().replace("\u2019", "'"))
    t = " ".join(t.split())
    return t.replace("'", "") if t.replace("'", "") in YES_PHRASES | NO_PHRASES else t


def classify(text: str) -> Reply:
    """YES or NO only for an exact allow-listed phrase (case, punctuation and emoji ignored)."""
    t = normalize(text)
    if t in YES_PHRASES:
        return Reply.YES
    if t in NO_PHRASES:
        return Reply.NO
    return Reply.UNCLEAR
