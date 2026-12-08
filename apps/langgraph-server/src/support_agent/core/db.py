"""Connection pools for help-center search, opened lazily on first use.

The sync pool serves `search_help_center`, the async pool `asearch_help_center`.
"""

from __future__ import annotations

import asyncio
import threading

from pgvector.psycopg import register_vector, register_vector_async
from psycopg_pool import AsyncConnectionPool, ConnectionPool

from support_agent.config import get_settings

_pool: ConnectionPool | None = None
_async_pool: AsyncConnectionPool | None = None
_pool_lock = threading.Lock()
_async_pool_lock = asyncio.Lock()


def get_pool() -> ConnectionPool:
    global _pool
    with _pool_lock:
        if _pool is None:
            settings = get_settings()
            _pool = ConnectionPool(
                settings.database_conninfo,
                min_size=1,
                max_size=settings.retrieval.pool_max_size,
                timeout=settings.retrieval.pool_timeout_seconds,
                configure=register_vector,
                open=True,
            )
        return _pool


async def get_async_pool() -> AsyncConnectionPool:
    global _async_pool
    async with _async_pool_lock:
        if _async_pool is None:
            settings = get_settings()
            pool = AsyncConnectionPool(
                settings.database_conninfo,
                min_size=1,
                max_size=settings.retrieval.pool_max_size,
                timeout=settings.retrieval.pool_timeout_seconds,
                configure=register_vector_async,
                open=False,
            )
            await pool.open()
            _async_pool = pool
        return _async_pool


async def close_pools() -> None:
    global _pool, _async_pool
    if _async_pool is not None:
        await _async_pool.close()
        _async_pool = None
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None
