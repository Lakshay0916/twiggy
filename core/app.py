"""FastAPI app factory: REST under /api, the MCP server at /mcp, and the order simulator."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from starlette.routing import Route

from core.api import auth, cart, eval, orders, profile, restaurants
from core.api.errors import install_error_handlers
from core.api.ratelimit import SlidingWindowLimiter
from core.config import Settings, get_settings, production_problems
from core.db.session import make_engine, make_sessionmaker
from core.domain.clock import Clock, SystemClock
from core.domain.eta import DeliveryParams
from core.domain.pricing import PricingParams
from core.mcp_server.auth import BearerAuth
from core.mcp_server.server import build_mcp_server
from core.simulator.lifecycle import OrderBus, Simulator

WEB_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    *,
    genie: bool = True,
    web_dist: Path | None = WEB_DIST,
) -> FastAPI:
    settings = settings or get_settings()
    if settings.app_env == "production" and (problems := production_problems(settings)):
        raise SystemExit("refusing to start in production:\n  - " + "\n  - ".join(problems))
    clock = clock or SystemClock()
    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        simulator: Simulator = app.state.simulator
        if settings.sim_enabled:
            simulator.start()
        try:
            async with app.state.mcp.session_manager.run():
                yield
        finally:
            await simulator.stop()
            if getattr(app.state, "genie", None) is not None:
                await app.state.genie.close()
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

    # MCP: Streamable HTTP at /mcp, bearer auth in front of it (401 before any tool runs)
    mcp = build_mcp_server(app.state)
    mcp.streamable_http_app()  # creates mcp.session_manager
    app.state.mcp = mcp
    mcp_endpoint = BearerAuth(StreamableHTTPASGIApp(mcp.session_manager), app.state)
    app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint))
    app.router.routes.append(Route("/mcp/", endpoint=mcp_endpoint))

    install_error_handlers(app)
    app.include_router(auth.router)
    app.include_router(profile.router)
    app.include_router(eval.router)
    app.include_router(restaurants.router)
    app.include_router(cart.router)
    app.include_router(orders.router)

    if genie:  # the chat agent; its model and checkpointer are built on first use
        from genie.api import mount

        mount(app, settings)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    if web_dist is not None and (web_dist / "index.html").is_file():
        mount_spa(app, web_dist)

    return app


def mount_spa(app: FastAPI, dist: Path) -> None:
    """Serve the built web app: real files as they are, any other path gets index.html so the
    client-side router can handle it. API, MCP and Genie paths are never shadowed."""
    root = dist.resolve()
    reserved = ("api/", "mcp", "genie/", "health", "docs", "openapi.json", "redoc")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith(reserved):
            raise HTTPException(404, "Not Found")
        target = (root / path).resolve()
        if path and target.is_file() and target.is_relative_to(root):
            return FileResponse(target)
        return FileResponse(root / "index.html")


app = create_app()
