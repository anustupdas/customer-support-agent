"""Process-wide Langfuse client for prompt management and tracing. Optional."""

from __future__ import annotations

import logging
from contextlib import AbstractContextManager, nullcontext
from typing import Any

from support_agent.config import Settings

logger = logging.getLogger(__name__)

_client: Any | None = None


def initialize_langfuse(settings: Settings) -> Any | None:
    """Create the Langfuse client once at startup. Returns None when Langfuse is off."""
    global _client
    if not settings.langfuse_configured:
        if settings.langfuse.enabled:
            logger.warning("Langfuse is enabled but its keys are missing; using local prompts without tracing")
        _client = None
        return None

    from langfuse import Langfuse

    try:
        _client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_base_url,
            environment=settings.environment,
            timeout=settings.langfuse.timeout_seconds,
        )
    except Exception:
        logger.exception("Langfuse client failed to start; using local prompts without tracing")
        _client = None
        return None
    logger.info("Langfuse ready at %s", settings.langfuse_base_url)
    return _client


def get_langfuse() -> Any | None:
    return _client


def langfuse_callbacks() -> list[Any]:
    """LangChain callback handlers that send the run to Langfuse, if it is configured."""
    if _client is None:
        return []
    from langfuse.langchain import CallbackHandler

    return [CallbackHandler()]


def trace_attributes(*, session_id: str, name: str, tags: list[str]) -> AbstractContextManager[Any]:
    """Put every span of a run in one named trace and session. Enter it in the task that runs the
    graph: the callback handler cannot do this itself because LangChain runs it in a copied context."""
    if _client is None:
        return nullcontext()
    from langfuse import propagate_attributes

    return propagate_attributes(session_id=session_id, trace_name=name, tags=tags)


def flush_langfuse() -> None:
    if _client is None:
        return
    try:
        _client.flush()
    except Exception:
        logger.warning("Langfuse flush failed", exc_info=True)
