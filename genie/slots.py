"""What one user message asks for, extracted by a structured-output model call.

The slots steer Genie (route, constraints to pass, the clarifying question), but nothing
in them can place an order or loosen a rule: the confirmation gate uses its own allow-list
(``genie.confirm``) and the server re-checks every limit.
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

Intent = Literal["order", "edit", "question", "track", "cancel", "chitchat"]
Spice = Literal["spicy", "mild", "less_spicy_than_current"]


class Slots(BaseModel):
    intent: Intent = Field(
        default="question",
        description="order: wants food; edit: change the current cart or order summary; question; "
        "track: a placed order's status; cancel: cancel a placed order; chitchat",
    )
    food_terms: list[str] = Field(
        default_factory=list,
        description="dish or ingredient words the user wants, lowercase, e.g. ['paneer', 'biryani']; "
        "not generic words like 'something' or 'food'",
    )
    cuisine: str | None = Field(default=None, description="e.g. 'South Indian', 'Chinese'")
    spice: Spice | None = Field(
        default=None,
        description="spicy (spicy, hot, teekha), mild (mild, not spicy), "
        "less_spicy_than_current ('something less spicy' than a dish already chosen)",
    )
    max_total_rupees: float | None = Field(
        default=None, description="'under ₹300', 'below 300', '300 tak' -> 300", gt=0
    )
    raises_limit: bool = Field(
        default=False,
        description="true only if the user explicitly allows a higher total than their earlier limit: "
        "'up to ₹600 is fine', 'raise my budget to 550', 'go over the limit, it's ok', 'yes, raise it'",
    )
    max_eta_min: int | None = Field(
        default=None, description="'in 30 minutes', 'within half an hour' -> 30", gt=0
    )
    quantity: int | None = Field(default=None, description="'make it two' -> 2", ge=0, le=20)
    avoid_allergens: list[str] = Field(
        default_factory=list, description="'no peanuts' -> ['peanut']; 'allergic to milk' -> ['milk']"
    )
    diet: str | None = Field(
        default=None,
        description="a diet the user states: 'I'm vegetarian' -> veg, jain, eggetarian, non-veg -> nonveg",
    )
    references: list[str] = Field(
        default_factory=list,
        description="phrases pointing at something earlier: 'the usual', 'it', 'the paneer', 'same again'",
    )
    language: Literal["en", "hinglish"] = Field(
        default="en", description="hinglish if the message mixes Hindi and English"
    )
    is_confirmation: Literal["yes", "no", "edit", "none"] = Field(
        default="none",
        description="only when Genie's last message asked to confirm an order: yes / no if the message "
        "accepts / declines it, edit if it asks for a change, else none",
    )


EXTRACT_PROMPT = """\
You read one message from a user of Twiggy, a food delivery app in India, and fill in the slots
that describe what this message asks for. Leave a slot empty when the message doesn't say it.
Prices are in rupees. Genie is the ordering assistant.

Conversation state: {mode}
Genie's last message: {last_reply}
"""


class Extractor(Protocol):
    async def __call__(self, text: str, *, mode: str, last_reply: str | None) -> Slots: ...


class ExtractionFailed(RuntimeError):
    """The message couldn't be read (no model answered, or its answer didn't parse)."""


class LLMExtractor:
    """Slots from a chat model's structured output. A failure raises ``ExtractionFailed``:
    acting on empty slots would drop the limits the user said in this message (F13), so
    Genie answers "busy, nothing was ordered" instead."""

    def __init__(self, llm: Any) -> None:
        self.model = llm.with_structured_output(Slots)

    async def __call__(self, text: str, *, mode: str, last_reply: str | None) -> Slots:
        from langchain_core.messages import HumanMessage, SystemMessage

        system = EXTRACT_PROMPT.format(mode=mode, last_reply=(last_reply or "(none)")[:600])
        try:
            out = await self.model.ainvoke([SystemMessage(system), HumanMessage(text)])
            return out if isinstance(out, Slots) else Slots.model_validate(out)
        except Exception as e:
            log.warning("slot extraction failed: %s", e)
            raise ExtractionFailed(str(e)) from e
