"""The app refuses to start in production with settings that would be unsafe there."""

from __future__ import annotations

from typing import Any

import pytest

from core.app import create_app
from core.config import Settings, production_problems

GOOD: dict[str, Any] = {
    "app_env": "production",
    "jwt_secret": "x" * 40,
    "cookie_secure": True,
    "database_url": "postgresql+asyncpg://u:p@ep-cool-1.neon.tech/twiggy?ssl=require",
}


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **{**GOOD, **overrides})


def test_a_proper_production_config_has_no_problems() -> None:
    assert production_problems(settings()) == []


@pytest.mark.parametrize(
    ("override", "fragment"),
    [
        ({"jwt_secret": "change-me"}, "JWT_SECRET"),
        ({"jwt_secret": "short"}, "JWT_SECRET"),
        ({"cookie_secure": False}, "COOKIE_SECURE"),
        ({"database_url": "postgresql+asyncpg://t:t@localhost:5434/twiggy"}, "localhost"),
        ({"sim_speed": 20.0}, "SIM_SPEED"),
    ],
)
def test_each_unsafe_setting_is_named(override: dict[str, Any], fragment: str) -> None:
    problems = production_problems(settings(**override))
    assert len(problems) == 1 and fragment in problems[0]


def test_the_app_refuses_to_start_with_them() -> None:
    with pytest.raises(SystemExit, match="refusing to start in production"):
        create_app(settings(jwt_secret="change-me"), genie=False, web_dist=None)


def test_development_is_not_checked() -> None:
    dev = Settings(_env_file=None, app_env="development")
    assert production_problems(dev)  # it would fail the checks...
    app = create_app(dev, genie=False, web_dist=None)  # ...but they only apply in production
    assert app.title
