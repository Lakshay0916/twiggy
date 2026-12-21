"""List prices, to report what a run *would* cost on paid tiers.

Our runs use free tiers, so the money actually spent is ₹0. These numbers turn the measured
tokens into a list-price estimate. They come from public price listings as of December 2026,
and sources disagree, so check the provider's own page and edit them here:
https://ai.google.dev/pricing, https://groq.com/pricing

USD per 1M tokens: (input, output). Output includes thinking tokens.
"""

from __future__ import annotations

from typing import Any

USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.5-flash": (1.50, 9.00),  # listed as deprecated (routes to 3.6 Flash) on some pages
    "gpt-oss-120b": (0.15, 0.60),  # Groq; one report says it rose to 0.33 / 0.71 in Dec 2026
}
USD_TO_INR = 88.0  # an assumption for the ₹ column; change it to today's rate


def price_of(model_name: str) -> tuple[float, float] | None:
    """The longest price-table key contained in the provider's model name."""
    hits = [k for k in USD_PER_MTOK if k in model_name]
    return USD_PER_MTOK[max(hits, key=len)] if hits else None


def cost_usd(usage: dict[str, dict[str, Any]]) -> tuple[float, list[str]]:
    """Cost of ``{model: {input_tokens, output_tokens, ...}}``, and models with no price."""
    total, unpriced = 0.0, []
    for model, u in usage.items():
        p = price_of(model)
        if p is None:
            unpriced.append(model)
            continue
        total += (u.get("input_tokens", 0) * p[0] + u.get("output_tokens", 0) * p[1]) / 1_000_000
    return total, unpriced
