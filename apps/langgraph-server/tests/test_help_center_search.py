from __future__ import annotations

import os

import pytest
from openai import OpenAIError

from support_agent.core.db import close_pools
from support_agent.tool import help_center_search
from support_agent.tool.help_center_search import (
    NO_MATCHES_MESSAGE,
    SEARCH_FAILED_MESSAGE,
    HelpCenterSearchError,
    _to_chunks,
    asearch_help_center,
    format_chunks,
    help_center_search_tool,
    search_help_center,
)
from tests.conftest import REFUND_URL, chunk

TOOL_CALL = {"name": "search_help_center", "args": {"query": "refund"}, "id": "c1", "type": "tool_call"}


def test_rows_below_min_similarity_are_dropped():
    rows = [("1", "A", None, "u1", "text", 0.61), ("2", "B", "h", "u2", "text", 0.12)]
    assert [c.url for c in _to_chunks(rows, min_similarity=0.25)] == ["u1"]


def test_format_chunks_numbers_passages_with_section_and_url():
    text = format_chunks([chunk()])
    assert text.startswith("[1] How can I refund a payment? > Refund via the Tebi Back Office\n")
    assert f"URL: {REFUND_URL}" in text


def test_sync_tool_returns_passages_and_artifact(monkeypatch):
    monkeypatch.setattr(help_center_search, "search_help_center", lambda query, limit=None: [chunk()])
    message = help_center_search_tool.invoke(TOOL_CALL)
    assert "[1] How can I refund a payment?" in message.content
    assert [source.url for source in message.artifact.sources] == [REFUND_URL]


async def test_async_tool_reports_no_matches(monkeypatch):
    async def empty(query, *, limit=None):
        return []

    monkeypatch.setattr(help_center_search, "asearch_help_center", empty)
    message = await help_center_search_tool.ainvoke(TOOL_CALL)
    assert message.content == NO_MATCHES_MESSAGE
    assert message.artifact.ok is True and message.artifact.sources == []


def test_sync_tool_turns_failures_into_guidance(monkeypatch):
    def broken(query, limit=None):
        raise HelpCenterSearchError("db down")

    monkeypatch.setattr(help_center_search, "search_help_center", broken)
    assert help_center_search_tool.invoke(TOOL_CALL).content == SEARCH_FAILED_MESSAGE


def test_embedding_errors_become_search_errors(monkeypatch):
    class BrokenEmbeddings:
        def embed_query(self, text):
            raise OpenAIError("rate limited")

    monkeypatch.setattr(help_center_search, "_embeddings", BrokenEmbeddings)
    with pytest.raises(HelpCenterSearchError, match="rate limited"):
        search_help_center("refund")


def test_query_length_is_validated():
    with pytest.raises(ValueError):
        help_center_search_tool.invoke({"query": "x" * 1000})


integration = pytest.mark.skipif(
    os.getenv("RUN_INTEGRATION") != "1", reason="set RUN_INTEGRATION=1 with Postgres and OPENAI_API_KEY"
)


@pytest.mark.integration
@integration
def test_live_sync_search_finds_refund_article():
    hits = search_help_center("refund a card payment")
    assert hits and "refund" in hits[0].title.lower()


@pytest.mark.integration
@integration
async def test_live_async_search_drops_off_topic_queries():
    try:
        assert await asearch_help_center("best wine pairing for steak") == []
    finally:
        await close_pools()
