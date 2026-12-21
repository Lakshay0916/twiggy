"""The chat model Genie and the evals use: a chain of free-tier models, tried in order.

Free tiers fail in two ways: a daily request limit (Gemini: per project and per model) and
"overloaded" errors. ``make_llm`` builds a ``ModelChain`` from the settings:

    LLM_MODEL with LLM_API_KEY, LLM_MODEL with LLM_API_KEY_2,
    each LLM_FALLBACK_MODELS model with each key, then GROQ_MODEL with GROQ_API_KEY.

A call goes to the first model in the chain; if it fails, to the next. A model that
reports a *daily* limit is skipped for an hour instead of being retried on every call. If
every model fails with a temporary error (a per-minute limit, an overload), the chain waits,
using the provider's "retry in N s" hint, and goes round again, up to 4 times. If it still
fails, ``ModelUnavailable`` is raised; Genie turns it into a "busy, try again" reply.
Safety never depends on which model answered: the rules are in code.

The chain records which models served calls (``served``), so eval reports say which model
produced their numbers.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from core.config import Settings

log = logging.getLogger(__name__)

RETRIES_ALONE = 8  # a single model: back off and retry through 429/503s
RETRIES_IN_CHAIN = 1  # several models: move on quickly instead
DAILY_LIMIT_PAUSE_SEC = 3600
ROUNDS = 4  # rounds through the chain when every model has a temporary error
BACKOFF_SEC = (5.0, 15.0, 30.0, 60.0)
MAX_WAIT_SEC = 65.0


class ModelUnavailable(RuntimeError):
    """Every model in the chain failed for this call."""


def is_daily_limit(error: BaseException | str) -> bool:
    text = str(error)
    return "PerDay" in text or "per day" in text.lower()


@dataclass
class _Shared:
    """State shared by a chain and the chains derived from it (bind_tools, structured output)."""

    names: list[str]
    paused_until: dict[int, float] = field(default_factory=dict)
    served: Counter[str] = field(default_factory=Counter)


class ModelChain:
    def __init__(self, models: Sequence[Any], names: Sequence[str], shared: _Shared | None = None) -> None:
        if not models:
            raise ValueError("a model chain needs at least one model")
        self.models = list(models)
        self.shared = shared or _Shared(list(names))

    @property
    def names(self) -> list[str]:
        return self.shared.names

    @property
    def served(self) -> Counter[str]:
        return self.shared.served

    def all_at_daily_limit(self) -> bool:
        """Every model is paused for its daily limit: nothing will answer for a while."""
        now = time.monotonic()
        return all(self.shared.paused_until.get(i, 0) > now for i in range(len(self.names)))

    def bind_tools(self, tools: Any, **kwargs: Any) -> ModelChain:
        return ModelChain([m.bind_tools(tools, **kwargs) for m in self.models], self.names, self.shared)

    def with_structured_output(self, schema: Any, **kwargs: Any) -> ModelChain:
        return ModelChain(
            [m.with_structured_output(schema, **kwargs) for m in self.models], self.names, self.shared
        )

    async def ainvoke(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        """The first model that answers. If every model fails only with temporary errors (a
        per-minute limit, overload, timeout), wait and go round again, up to ``ROUNDS`` times."""
        last: BaseException | None = None
        for round_no in range(ROUNDS):
            now = time.monotonic()
            waits: list[float] = []
            for i, model in enumerate(self.models):
                name = self.names[i]
                if self.shared.paused_until.get(i, 0) > now:
                    continue
                try:
                    out = await model.ainvoke(messages, *args, **kwargs)
                except Exception as e:  # any provider failure: try the next model
                    last = e
                    if is_daily_limit(e):
                        self.shared.paused_until[i] = now + DAILY_LIMIT_PAUSE_SEC
                        log.warning("%s: daily limit reached; skipping it for an hour", name)
                    else:
                        waits.append(retry_after(e, default=BACKOFF_SEC[round_no]))
                        log.warning("%s failed (%s); trying the next model", name, type(e).__name__)
                    continue
                self.shared.served[name] += 1
                return out
            if not waits or round_no == ROUNDS - 1:
                break  # only daily limits left, or out of rounds
            pause = min(min(waits), MAX_WAIT_SEC)
            log.warning("every model is busy; retrying in %.0f s", pause)
            await asyncio.sleep(pause)
        raise ModelUnavailable(f"no model in the chain could answer: {last}") from last


def retry_after(error: BaseException, *, default: float) -> float:
    """The provider's "retry in N s" hint, if it gave one."""
    m = re.search(r"retry in ([0-9.]+)s", str(error), re.IGNORECASE)
    return float(m.group(1)) + 1 if m else default


def make_llm(settings: Settings, model: str | None = None) -> ModelChain:
    """The chain from the settings (``model`` overrides LLM_MODEL), at temperature 0."""
    primary = model or settings.llm_model
    keys = [k for k in (settings.llm_api_key, settings.llm_api_key_2) if k]
    models = [primary, *[m.strip() for m in settings.llm_fallback_models.split(",") if m.strip()]]
    groq = bool(settings.groq_api_key and settings.groq_model)
    if not (keys and primary) and not groq:
        raise SystemExit(
            "This needs LLM_API_KEY and LLM_MODEL (or GROQ_API_KEY and GROQ_MODEL) in .env. See .env.example."
        )
    entries = [(m, k) for m in models for k in keys] if keys and primary else []
    retries = RETRIES_ALONE if len(entries) + groq == 1 else RETRIES_IN_CHAIN
    built, names = [], []
    for m, key in entries:
        built.append(_client(settings.llm_provider, m, key, settings.llm_base_url, retries))
        suffix = f"#key{keys.index(key) + 1}" if len(keys) > 1 else ""
        names.append(f"{settings.llm_provider}:{m}{suffix}")
    if groq:
        built.append(
            _client("groq", settings.groq_model, settings.groq_api_key, settings.groq_base_url, retries)
        )
        names.append(f"groq:{settings.groq_model}")
    return ModelChain(built, names)


def _client(provider: str, model: str, key: str, base_url: str, retries: int) -> Any:
    """One chat model.

    * ``gemini``: Google's native client. Gemini 3.x requires each tool call's
      ``thought_signature`` to be sent back on the next request; the OpenAI-compatible
      endpoint plus ``langchain-openai`` drops it and every second turn fails with a 400.
    * anything else (``groq``, ``openrouter``, ``openai``, Ollama): an OpenAI-compatible endpoint.
    """
    if provider.lower() == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model, api_key=key, temperature=0, timeout=120, retries=retries)
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model, api_key=key, base_url=base_url, temperature=0, timeout=120, max_retries=retries
    )
