"""The task under evaluation: replay an item's customer messages through the supervisor graph,
one turn at a time on a fresh thread, and collect what the customer would have seen plus the
help-center passages the agent was given."""

from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from langchain_core.callbacks import AsyncCallbackHandler
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph

from support_agent.constants import SEARCH_TOOL_NAME
from support_agent.evals.dataset import item_field
from support_agent.http_server.router.supervisor import build_run_config, create_message_input
from support_agent.http_server.schema.request.supervisor_request import SupervisorRequest
from support_agent.utils import message_text

_SOURCE_LINE = re.compile(r"^\W*Source:\W*(https?://\S+)", re.IGNORECASE | re.MULTILINE)
# One passage as rendered by `format_chunks`: "[n] Title > Heading", "URL: ...", then the text.
_PASSAGE = re.compile(
    r"^\[\d+\] (?P<title>[^\n]*)\nURL: (?P<url>\S+)\n(?P<content>.*?)(?=\n\n\[\d+\] |\Z)",
    re.MULTILINE | re.DOTALL,
)

_graph: CompiledStateGraph | None = None


def get_eval_graph() -> CompiledStateGraph:
    """Built on first use so the caller can initialize Langfuse first (prompt loading, tracing)."""
    global _graph
    if _graph is None:
        from support_agent.core.supervisor.supervisor import build_supervisor_graph

        _graph = build_supervisor_graph(checkpointer=InMemorySaver())
    return _graph


def cited_urls(reply: str) -> list[str]:
    return [url.rstrip(").,;>*`") for url in _SOURCE_LINE.findall(reply)]


def parse_passages(tool_output: str) -> list[dict[str, str]]:
    return [
        {"title": m["title"].strip(), "url": m["url"], "content": m["content"].strip()}
        for m in _PASSAGE.finditer(tool_output)
    ]


class SearchResultRecorder(AsyncCallbackHandler):
    """Keeps the passages `search_help_center` returned to the model. The chat history does not
    store tool results, so a callback is the only place to see exactly what the model read."""

    def __init__(self) -> None:
        self.passages: list[dict[str, str]] = []

    async def on_tool_end(self, output: Any, **_: Any) -> None:
        if getattr(output, "name", None) != SEARCH_TOOL_NAME:
            return
        for passage in parse_passages(message_text(getattr(output, "content", output))):
            if passage not in self.passages:
                self.passages.append(passage)


async def run_conversation(*, item: Any, **_: Any) -> dict[str, Any]:
    graph = get_eval_graph()
    thread_id = str(uuid4())
    recorder = SearchResultRecorder()
    turns: list[dict[str, str]] = []
    escalation: dict[str, Any] | None = None

    for message in item_field(item, "input")["messages"]:
        config = build_run_config(thread_id)
        config["callbacks"] = [*(config.get("callbacks") or []), recorder]
        events = [
            event
            async for _, event in graph.astream(
                create_message_input(SupervisorRequest(message=message)),
                config=config,
                stream_mode="custom",
                subgraphs=True,
            )
        ]
        reply = "".join(e["content"] for e in events if e.get("type") == "ConversationDelta")
        turns.append({"customer": message, "agent": reply})
        for event in events:
            if event.get("type") == "EscalationCreated":
                escalation = {k: event[k] for k in ("ticket_id", "reason", "category", "urgency", "summary")}

    reply = turns[-1]["agent"]
    return {
        "reply": reply,
        "turns": turns,
        "escalation": escalation,
        "retrieved_chunks": recorder.passages,
        "retrieved_urls": sorted({p["url"] for p in recorder.passages}),
        "cited_urls": cited_urls(reply),
    }
