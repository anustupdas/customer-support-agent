from __future__ import annotations

import os

# Tests must never send traces or read prompts from the real Langfuse project.
os.environ["LANGFUSE__ENABLED"] = "false"

import json  # noqa: E402
from collections.abc import Callable, Iterator  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
from langchain_core.language_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph.state import CompiledStateGraph  # noqa: E402
from pydantic import Field  # noqa: E402

from support_agent.config import Settings  # noqa: E402
from support_agent.core.supervisor.supervisor import build_supervisor_agent, build_supervisor_graph  # noqa: E402
from support_agent.http_server.router.supervisor import create_message_input  # noqa: E402
from support_agent.http_server.schema.request.supervisor_request import SupervisorRequest  # noqa: E402
from support_agent.tool import help_center_search  # noqa: E402
from support_agent.tool.help_center_search import HelpCenterChunk  # noqa: E402

REFUND_URL = "https://help.tebi.co/en/articles/489046-how-can-i-refund-a-payment"
SPLIT_URL = "https://help.tebi.co/en/articles/482788-split-payments"


class ScriptedChatModel(BaseChatModel):
    """Returns scripted replies in order and records every message list it was called with."""

    responses: list[AIMessage]
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        return self

    def _next(self, messages: list[BaseMessage]) -> AIMessage:
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("ScriptedChatModel ran out of responses")
        return self.responses.pop(0)

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])

    def _stream(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        message = self._next(messages)
        words = message.content.split(" ") if isinstance(message.content, str) and message.content else []
        for i, word in enumerate(words):
            yield ChatGenerationChunk(message=AIMessageChunk(content=word if i == 0 else f" {word}"))
        if message.tool_calls:
            tool_call_chunks = [
                {"name": call["name"], "args": json.dumps(call["args"]), "id": call["id"], "index": i}
                for i, call in enumerate(message.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=tool_call_chunks))


class FailingChatModel(ScriptedChatModel):
    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        raise RuntimeError("summary model down")


def tool_call(name: str, call_id: str = "call_1", **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def chunk(
    url: str = REFUND_URL, title: str = "How can I refund a payment?", similarity: float = 0.7
) -> HelpCenterChunk:
    return HelpCenterChunk(
        article_id="489046",
        title=title,
        heading="Refund via the Tebi Back Office",
        url=url,
        content="Go to Back Office > Payments > Transactions and select Refund.",
        similarity=similarity,
    )


async def stream_turn(graph: CompiledStateGraph, *, thread_id: str, message: str) -> list[dict[str, Any]]:
    """Run one turn like the /supervisor/stream endpoint and return the streamed events."""
    return [
        event
        async for _, event in graph.astream(
            create_message_input(SupervisorRequest(message=message)),
            config={"configurable": {"thread_id": thread_id}},
            stream_mode="custom",
            subgraphs=True,
        )
    ]


@pytest.fixture
def fake_search(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace pgvector search with two fixed chunks and record the queries."""
    queries: list[str] = []

    async def fake(query: str, *, limit: int | None = None) -> list[HelpCenterChunk]:
        queries.append(query)
        return [chunk(), chunk(url=SPLIT_URL, title="Split payments", similarity=0.4)]

    monkeypatch.setattr(help_center_search, "asearch_help_center", fake)
    return queries


@pytest.fixture
def make_graph() -> Callable[..., Any]:
    def build(
        responses: list[AIMessage],
        *,
        summary_model: BaseChatModel | None = None,
        settings: Settings | None = None,
    ):
        model = ScriptedChatModel(responses=responses)
        summary = summary_model or ScriptedChatModel(responses=[AIMessage(content="[COMPRESSED_CONTEXT]\n- x")])
        agent = build_supervisor_agent(model=model, summary_model=summary, settings=settings or Settings())
        return build_supervisor_graph(checkpointer=InMemorySaver(), supervisor_agent=agent), model

    return build
