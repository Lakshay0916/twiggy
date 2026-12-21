"""The chat model, from LLM_PROVIDER / LLM_MODEL / LLM_API_KEY (Genie and the evals share it)."""

from __future__ import annotations

from typing import Any

from core.config import Settings

RETRIES = 8  # free tiers answer 429/503 under load; both clients back off between tries


def make_llm(settings: Settings, model: str | None = None) -> Any:
    """A chat model at temperature 0.

    * ``gemini``: Google's native client. Gemini 3.x requires each tool call's
      ``thought_signature`` to be sent back on the next request; the OpenAI-compatible
      endpoint plus ``langchain-openai`` drops it and every second turn fails with a 400.
    * anything else (``openrouter``, ``openai``): an OpenAI-compatible endpoint at LLM_BASE_URL.
    """
    model = model or settings.llm_model
    if not settings.llm_api_key or not model:
        raise SystemExit(
            "This needs LLM_API_KEY and LLM_MODEL (and LLM_BASE_URL for a non-OpenRouter provider) in .env."
        )
    if settings.llm_provider.lower() == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=model, api_key=settings.llm_api_key, temperature=0, timeout=120, retries=RETRIES
        )
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        temperature=0,
        timeout=120,
        max_retries=RETRIES,
    )
