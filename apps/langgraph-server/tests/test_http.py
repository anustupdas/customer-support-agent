from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from support_agent.constants import SEARCH_TOOL_NAME
from support_agent.http_server.app import create_app
from support_agent.http_server.router import supervisor as supervisor_router
from support_agent.http_server.support.utils import sse_keepalive
from tests.conftest import REFUND_URL, tool_call


@pytest.fixture
def client(make_graph, fake_search):
    graph, _ = make_graph(
        [
            tool_call(SEARCH_TOOL_NAME, query="refund card payment"),
            AIMessage(content=f"Use Back Office > Payments > Transactions.\nSource: {REFUND_URL}"),
            AIMessage(content="Anything else?"),
        ]
    )
    with TestClient(create_app(supervisor_graph=graph)) as test_client:
        yield test_client


def _parse_sse(text: str) -> list[tuple[str, str]]:
    frames = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        frames.append((fields["event"], fields["data"]))
    return frames


def test_stream_then_history(client):
    response = client.post("/supervisor/stream", json={"message": "  how do I refund?  "})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    thread_id = response.headers["x-thread-id"]

    frames = _parse_sse(response.text)
    names = [name for name, _ in frames]
    assert names[:3] == ["HelpCenterSearchStarted", "HelpCenterSearched", "ConversationStarted"]
    assert names[-2:] == ["ConversationEnded", "END"]
    assert frames[-1][1] == "[DONE]"
    reply = "".join(json.loads(data)["content"] for name, data in frames if name == "ConversationDelta")
    assert reply.startswith("Use Back Office")

    follow_up = client.post("/supervisor/stream", json={"message": "thanks", "thread_id": thread_id})
    assert follow_up.status_code == 200

    messages = client.post("/supervisor/history", json={"thread_id": thread_id}).json()["messages"]
    assert [(m["type"], m["content"]) for m in messages] == [
        ("human", "how do I refund?"),
        ("ai", reply),
        ("human", "thanks"),
        ("ai", "Anything else?"),
    ]
    assert messages[1]["response_metadata"]["events"][0]["type"] == "HelpCenterSearched"


def test_history_of_unknown_thread_is_empty(client):
    assert client.post("/supervisor/history", json={"thread_id": str(uuid4())}).json() == {"messages": []}


@pytest.mark.parametrize(
    "payload", [{"message": "   "}, {"message": "x" * 5000}, {"message": "hi", "thread_id": "nope"}]
)
def test_invalid_requests_are_rejected(client, payload):
    assert client.post("/supervisor/stream", json=payload).status_code == 422


class _FailingGraph:
    def astream(self, **kwargs):
        async def events():
            raise RuntimeError("database password=hunter2")
            yield  # pragma: no cover

        return events()


class _SlowGraph:
    def astream(self, **kwargs):
        async def events():
            await asyncio.sleep(0.05)
            yield ((), {"type": "ConversationStarted", "id": "x"})

        return events()


async def _frames(graph) -> list[str]:
    return [frame async for frame in supervisor_router.message_generator(graph, {}, str(uuid4()))]


async def test_failure_sends_generic_error_then_end():
    frames = await _frames(_FailingGraph())
    assert [frame.split("\n")[0] for frame in frames] == ["event: error", "event: END"]
    assert "hunter2" not in frames[0]


async def test_keepalive_is_sent_while_waiting(monkeypatch):
    monkeypatch.setenv("SERVER__SSE_KEEPALIVE_SECONDS", "0.01")
    supervisor_router.get_settings.cache_clear()
    try:
        frames = await _frames(_SlowGraph())
    finally:
        supervisor_router.get_settings.cache_clear()
    assert frames[0] == sse_keepalive()
    assert frames[-2].startswith("event: ConversationStarted\n")


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
