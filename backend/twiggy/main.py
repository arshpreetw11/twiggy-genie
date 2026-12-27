"""Application entry point: REST API, MCP endpoint, simulator and the built web app."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.routing import Route

from twiggy import mcp_server
from twiggy.api import account, chat, commerce
from twiggy.config import get_settings
from twiggy.db import session_scope
from twiggy.domain.errors import DomainError
from twiggy.seed import init_db
from twiggy.services import orders

logger = logging.getLogger("twiggy")


async def _simulate() -> None:
    """Advance active orders. Reads advance them too, so a missed tick only delays a push."""

    def tick() -> None:
        with session_scope() as db:
            orders.tick(db)

    while True:
        try:
            await anyio.to_thread.run_sync(tick)
        except Exception:
            logger.exception("simulator tick failed")
        await asyncio.sleep(get_settings().sim_tick_seconds)


def create_app() -> FastAPI:
    mcp_app = mcp_server.build_app()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await anyio.to_thread.run_sync(init_db)
        async with mcp_server.server.session_manager.run():
            simulator = asyncio.create_task(_simulate())
            yield
            simulator.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await simulator

    app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, error: DomainError) -> JSONResponse:
        return JSONResponse(error.payload(), status_code=error.status)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        with session_scope() as db:
            db.execute(text("select 1"))
        return {"status": "ok"}

    app.include_router(account.router)
    app.include_router(commerce.router)
    app.include_router(chat.router)
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))

    dist = get_settings().web_dist
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"))

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(dist / "index.html")

    return app
