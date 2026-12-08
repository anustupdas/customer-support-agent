"""Semantic search over the help-center chunks in pgvector.

`search_help_center` and `asearch_help_center` are the plain retrieval functions;
`help_center_search_tool` wraps both for the agent, turns failures into a message the
model can act on, and returns a HelpCenterSearched event as its artifact.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

import psycopg
from langchain_core.tools import StructuredTool
from langchain_openai import OpenAIEmbeddings
from openai import OpenAIError
from pgvector import Vector
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field

from support_agent.config import get_settings
from support_agent.constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL, MAX_SEARCH_QUERY_CHARS, SEARCH_TOOL_NAME
from support_agent.core.db import get_async_pool, get_pool
from support_agent.core.stream_events.events import HelpCenterSearched, HelpCenterSearchStarted, SearchSource
from support_agent.core.stream_events.stream_writer import get_stream_writer

logger = logging.getLogger(__name__)

SEARCH_SQL = """
    SELECT article_id, title, heading, source_url, content,
           1 - (embedding <=> %(embedding)s) AS similarity
    FROM help_center_chunks
    WHERE model_name = %(model_name)s
    ORDER BY embedding <=> %(embedding)s
    LIMIT %(limit)s
"""

NO_MATCHES_MESSAGE = (
    "No help-center passage matched this query. Try one different query if another product area "
    "could apply; otherwise tell the customer the help center does not cover this."
)
SEARCH_FAILED_MESSAGE = (
    "Help-center search is temporarily unavailable. Do not answer from memory. Tell the customer you "
    "cannot look this up right now and offer to hand the question to a colleague."
)


class HelpCenterSearchError(RuntimeError):
    """The embedding call or the database query failed."""


@dataclass(frozen=True)
class HelpCenterChunk:
    article_id: str
    title: str
    heading: str | None
    url: str
    content: str
    similarity: float


class HelpCenterSearchInput(BaseModel):
    query: str = Field(
        min_length=2,
        max_length=MAX_SEARCH_QUERY_CHARS,
        description="Standalone English search query with Tebi product terms and the customer's goal.",
    )


@lru_cache
def _embeddings() -> OpenAIEmbeddings:
    settings = get_settings()
    return OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        dimensions=EMBEDDING_DIMENSION,
        api_key=settings.openai_api_key,
        max_retries=settings.agent.llm_max_retries,
        request_timeout=settings.agent.llm_timeout_seconds,
        # Queries are short; skipping the tokenizer check avoids a tiktoken download at runtime.
        check_embedding_ctx_length=False,
    )


def search_help_center(query: str, *, limit: int | None = None) -> list[HelpCenterChunk]:
    settings = get_settings().retrieval
    try:
        embedding = _embeddings().embed_query(query)
        with get_pool().connection() as conn:
            rows = conn.execute(SEARCH_SQL, _params(embedding, limit or settings.top_k)).fetchall()
    except (OpenAIError, psycopg.Error, PoolTimeout) as exc:
        raise HelpCenterSearchError(str(exc)) from exc
    return _to_chunks(rows, settings.min_similarity)


async def asearch_help_center(query: str, *, limit: int | None = None) -> list[HelpCenterChunk]:
    settings = get_settings().retrieval
    try:
        embedding = await _embeddings().aembed_query(query)
        pool = await get_async_pool()
        async with pool.connection() as conn:
            cursor = await conn.execute(SEARCH_SQL, _params(embedding, limit or settings.top_k))
            rows = await cursor.fetchall()
    except (OpenAIError, psycopg.Error, PoolTimeout) as exc:
        raise HelpCenterSearchError(str(exc)) from exc
    return _to_chunks(rows, settings.min_similarity)


def format_chunks(chunks: list[HelpCenterChunk]) -> str:
    """Render chunks as numbered passages for the model."""
    blocks = []
    for number, chunk in enumerate(chunks, start=1):
        section = f" > {chunk.heading}" if chunk.heading and chunk.heading != chunk.title else ""
        blocks.append(f"[{number}] {chunk.title}{section}\nURL: {chunk.url}\n{chunk.content}")
    return "\n\n".join(blocks)


def _params(embedding: list[float], limit: int) -> dict[str, Any]:
    return {"embedding": Vector(embedding), "model_name": EMBEDDING_MODEL, "limit": limit}


def _to_chunks(rows: list[tuple[Any, ...]], min_similarity: float) -> list[HelpCenterChunk]:
    chunks = [
        HelpCenterChunk(
            article_id=row[0],
            title=row[1],
            heading=row[2],
            url=row[3],
            content=row[4],
            similarity=round(float(row[5]), 4),
        )
        for row in rows
    ]
    return [chunk for chunk in chunks if chunk.similarity >= min_similarity]


def _searched(event_id: UUID, query: str, chunks: list[HelpCenterChunk]) -> tuple[str, HelpCenterSearched]:
    logger.info("help_center_search query=%r hits=%d", query, len(chunks))
    sources: dict[str, SearchSource] = {}
    for chunk in chunks:
        sources.setdefault(chunk.url, SearchSource(title=chunk.title, heading=chunk.heading, url=chunk.url))
    event = HelpCenterSearched(id=event_id, query=query, ok=True, sources=list(sources.values()))
    get_stream_writer()(event)
    return (format_chunks(chunks) if chunks else NO_MATCHES_MESSAGE), event


def _search_failed(event_id: UUID, query: str) -> tuple[str, HelpCenterSearched]:
    logger.exception("help_center_search failed query=%r", query)
    event = HelpCenterSearched(id=event_id, query=query, ok=False)
    get_stream_writer()(event)
    return SEARCH_FAILED_MESSAGE, event


def _run_tool(query: str) -> tuple[str, HelpCenterSearched]:
    event_id = uuid4()
    get_stream_writer()(HelpCenterSearchStarted(id=event_id, query=query))
    try:
        return _searched(event_id, query, search_help_center(query))
    except HelpCenterSearchError:
        return _search_failed(event_id, query)


async def _arun_tool(query: str) -> tuple[str, HelpCenterSearched]:
    event_id = uuid4()
    get_stream_writer()(HelpCenterSearchStarted(id=event_id, query=query))
    try:
        return _searched(event_id, query, await asearch_help_center(query))
    except HelpCenterSearchError:
        return _search_failed(event_id, query)


help_center_search_tool = StructuredTool.from_function(
    func=_run_tool,
    coroutine=_arun_tool,
    name=SEARCH_TOOL_NAME,
    description=(
        "Search the Tebi help center. Use a standalone English query with Tebi product terms. "
        "Returns numbered passages with article title, section, URL and text."
    ),
    args_schema=HelpCenterSearchInput,
    response_format="content_and_artifact",
)
