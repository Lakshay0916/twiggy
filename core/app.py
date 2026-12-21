"""FastAPI app factory. The lifespan runs the order simulator; the MCP mount comes in Phase 5."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI

from core.api import auth, cart, eval, orders, profile, restaurants
from core.api.errors import install_error_handlers
from core.api.ratelimit import SlidingWindowLimiter
from core.config import Settings, get_settings
from core.db.session import make_engine, make_sessionmaker
from core.domain.clock import Clock, SystemClock
from core.domain.eta import DeliveryParams
from core.domain.pricing import PricingParams
from core.simulator.lifecycle import OrderBus, Simulator


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or get_settings()
    clock = clock or SystemClock()
    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        simulator: Simulator = app.state.simulator
        if settings.sim_enabled:
            simulator.start()
        try:
            yield
        finally:
            await simulator.stop()
            await engine.dispose()

    app = FastAPI(title="Twiggy Commerce API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.clock = clock
    app.state.engine = engine
    app.state.sessionmaker = make_sessionmaker(engine)
    app.state.delivery = DeliveryParams(
        road_factor=settings.road_factor,
        speed_kmph=settings.city_speed_kmph,
        pickup_buffer_min=settings.pickup_buffer_min,
        max_delivery_km=settings.max_delivery_km,
    )
    app.state.pricing = PricingParams(
        gst_percent=settings.gst_percent,
        delivery_fee_paise=settings.delivery_fee_paise,
        high_value_threshold_paise=settings.high_value_threshold_paise,
    )
    app.state.eval_limiter = SlidingWindowLimiter(
        settings.eval_token_rate_per_hour, timedelta(hours=1), clock
    )

    app.state.bus = OrderBus()
    app.state.simulator = Simulator(
        app.state.sessionmaker, clock, app.state.bus, tick_sec=settings.sim_tick_sec
    )

    install_error_handlers(app)
    app.include_router(auth.router)
    app.include_router(profile.router)
    app.include_router(eval.router)
    app.include_router(restaurants.router)
    app.include_router(cart.router)
    app.include_router(orders.router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
