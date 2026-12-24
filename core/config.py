"""All runtime configuration. Every env var used anywhere is declared here."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"  # "production" turns on the startup checks below
    database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:5434/twiggy"

    jwt_secret: str = "change-me"  # noqa: S105 - dev default, overridden in prod
    jwt_ttl_min: int = 1440
    cookie_name: str = "twiggy_session"
    cookie_secure: bool = False  # true in prod (HTTPS)
    trust_proxy: bool = True  # use X-Forwarded-For for rate limiting behind Railway/Fly
    max_city_radius_km: float = 25.0  # a pinned address must be this close to its city centroid
    eval_token_enabled: bool = True
    eval_token_ttl_days: int = 7
    eval_token_rate_per_hour: int = 300

    # Delivery / ETA (see docs/DATA_NOTES.md §5). ETA = prep + ceil(travel), travel on road km.
    road_factor: float = 1.3
    city_speed_kmph: float = 20.0
    pickup_buffer_min: int = 0
    max_delivery_km: float = 16.0  # road km; covers every restaurant from its city centroid

    # Budget (see docs/DATA_NOTES.md §9): per-request max_total is a hard cap on the
    # grand total (items + fees + taxes); the profile budget is a soft cap needing budget_ack.
    high_value_threshold_paise: int = 200_000

    # Pricing (see ARCHITECTURE.md). Menu prices already include GST; it's shown as a
    # component, never added on top, so a ₹290 dish costs ₹290 against "under ₹300".
    gst_percent: float = 5.0
    delivery_fee_paise: int = 0

    # Checkout and order lifecycle (see ARCHITECTURE.md)
    preview_ttl_sec: int = 300  # a confirmation id is valid this long
    sim_enabled: bool = True  # run the order-lifecycle simulator in the app
    sim_speed: float = 1.0  # >1 runs the lifecycle faster (eval / demo)
    sim_tick_sec: float = 2.0  # how often the simulator looks for due orders

    # Suggestions (Phase 11): current weather from Open-Meteo (free, no key) by city centroid,
    # cached per city. Off, or failing, means time-of-day suggestions only.
    weather_enabled: bool = True
    weather_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_ttl_min: int = 30
    weather_timeout_sec: float = 3.0

    # Group orders (Phase 11): how long an invite link (and the group) stays open, where the web
    # app lives for the link (empty = the API's own URL), how often the live view checks for changes
    group_ttl_min: int = 120
    public_url: str = ""
    group_poll_sec: float = 1.0

    dataset_url: str = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
    dataset_dir: str = "data/raw/twiggy_genie_v1"

    # The model chain (genie/llm.py): every LLM_MODEL / LLM_FALLBACK_MODELS model with every
    # key, in order, then Groq. A provider's daily limit or outage moves on to the next one.
    llm_provider: str = "openrouter"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_api_key_2: str = ""  # a second key, from a different project (free quotas are per project)
    llm_fallback_models: str = ""  # comma-separated, same provider, tried after LLM_MODEL
    llm_base_url: str = "https://openrouter.ai/api/v1"
    groq_api_key: str = ""  # optional backup provider (OpenAI-compatible); used when both are set
    groq_model: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Build Genie (model client, checkpointer pool, graph) while the app starts, before /health
    # answers, so the first chat after a deploy isn't slow. Off by default: dev and CI start fast
    # and without keys. On in the image. If it fails or takes too long, Genie builds on first use.
    genie_preload: bool = False
    genie_preload_timeout_sec: float = 60.0


DEV_JWT_SECRET = "change-me"  # noqa: S105 - the default above, refused in production


def production_problems(settings: Settings) -> list[str]:
    """What would make a production deployment unsafe; empty when it's fine."""
    from sqlalchemy import make_url

    problems = []
    if settings.jwt_secret == DEV_JWT_SECRET or len(settings.jwt_secret) < 32:
        problems.append("JWT_SECRET must be set to a random value of at least 32 characters")
    if not settings.cookie_secure:
        problems.append("COOKIE_SECURE must be true (the site is served over HTTPS)")
    host = make_url(settings.database_url).host or ""
    if host in {"localhost", "127.0.0.1", "::1"}:
        problems.append("DATABASE_URL points at localhost; use the production database")
    if settings.sim_speed != 1.0:
        problems.append("SIM_SPEED must be 1 in production (real-time order lifecycle)")
    return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
