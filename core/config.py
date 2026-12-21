"""All runtime configuration. Every env var used anywhere is declared here."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://twiggy:twiggy@localhost:5432/twiggy"

    jwt_secret: str = "change-me"  # noqa: S105 - dev default, overridden in prod
    jwt_ttl_min: int = 1440
    eval_token_enabled: bool = True
    eval_token_ttl_days: int = 7
    eval_token_rate_per_hour: int = 300

    dataset_url: str = "https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip"
    dataset_dir: str = "data/raw/twiggy_genie_v1"

    llm_provider: str = "openrouter"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = "https://openrouter.ai/api/v1"


@lru_cache
def get_settings() -> Settings:
    return Settings()
