"""FastAPI app. Run with `uv run support-agent`."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph

from support_agent.config import get_settings
from support_agent.core.db import close_pools
from support_agent.core.langfuse_client import flush_langfuse, initialize_langfuse
from support_agent.core.language_utils import get_language_detector
from support_agent.core.supervisor.supervisor import build_supervisor_graph
from support_agent.http_server.router.supervisor import router as supervisor_router
from support_agent.utils import configure_logging

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if app.state.supervisor_graph is not None:
        yield
        return

    settings = get_settings()
    initialize_langfuse(settings)
    get_language_detector()
    async with AsyncExitStack() as stack:
        if settings.server.checkpointer == "postgres":
            checkpointer = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(settings.database_conninfo)
            )
            await checkpointer.setup()
        else:
            checkpointer = InMemorySaver()
        app.state.supervisor_graph = build_supervisor_graph(checkpointer=checkpointer)
        logger.info("Supervisor graph ready with %s checkpointer", settings.server.checkpointer)
        try:
            yield
        finally:
            app.state.supervisor_graph = None
            await close_pools()
            flush_langfuse()


def create_app(*, supervisor_graph: CompiledStateGraph | None = None) -> FastAPI:
    """`supervisor_graph` lets tests inject a prebuilt graph and skip startup wiring."""
    settings = get_settings()
    configure_logging(settings.server.log_level)
    app = FastAPI(title="Tebi support agent", version="0.1.0", lifespan=lifespan)
    app.state.supervisor_graph = supervisor_graph
    if settings.server.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.server.cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["*"],
            expose_headers=["X-Thread-Id"],
        )
    app.include_router(supervisor_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok" if app.state.supervisor_graph is not None else "starting"}

    return app


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "support_agent.http_server.app:create_app",
        factory=True,
        host=settings.server.host,
        port=settings.server.port,
        log_level=settings.server.log_level.lower(),
    )
