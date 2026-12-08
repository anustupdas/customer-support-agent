from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import suppress
from time import time_ns
from typing import Annotated, Any
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from openai import OpenAIError

from support_agent.config import get_settings
from support_agent.core.langfuse_client import langfuse_callbacks, trace_attributes
from support_agent.core.supervisor.constants import AGENT_NAME, SUPERVISOR_GRAPH_NAME
from support_agent.http_server.schema.request.chat_history_request import ChatHistoryRequest
from support_agent.http_server.schema.request.supervisor_request import SupervisorRequest
from support_agent.http_server.schema.response.chat_history_response import ChatHistoryResponse
from support_agent.http_server.support.utils import (
    SSE_HEADERS,
    langchain_to_chat_message,
    model_to_sse_str,
    sse_end,
    sse_error,
    sse_keepalive,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/supervisor", tags=["supervisor"])

# One turn at a time per conversation, so two quick messages cannot interleave on one thread.
_thread_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def get_supervisor_graph(request: Request) -> CompiledStateGraph:
    graph = getattr(request.app.state, "supervisor_graph", None)
    if graph is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The support agent is not ready")
    return graph


GraphDep = Annotated[CompiledStateGraph, Depends(get_supervisor_graph)]


def create_message_input(request_body: SupervisorRequest) -> dict[str, Any]:
    msg = HumanMessage(content=request_body.message)
    msg.response_metadata = {"timestamp": time_ns()}
    return {"messages": [msg]}


def build_run_config(thread_id: str) -> RunnableConfig:
    return RunnableConfig(
        configurable={"thread_id": thread_id, "run_id": str(uuid4())},
        recursion_limit=get_settings().agent.recursion_limit,
        callbacks=langfuse_callbacks(),
        run_name=SUPERVISOR_GRAPH_NAME,
    )


async def message_generator(
    graph: CompiledStateGraph,
    kwargs: dict[str, Any],
    thread_id: str,
) -> AsyncGenerator[str]:
    """
    Generate a stream of messages from the agent.

    This is the workhorse method for the /stream endpoint.
    Sends keep-alive events periodically to prevent proxy timeouts (Cloudflare, CloudFront, ALB).
    Uses asyncio.wait with timeout to send keep-alive events every `sse_keepalive_seconds`
    without interrupting the main graph event stream.
    """
    cancelled = False
    # Entered here, around the whole run: graph steps run in tasks created inside this scope and inherit it.
    with trace_attributes(session_id=thread_id, name=AGENT_NAME, tags=[AGENT_NAME]):
        try:
            async with _thread_locks.setdefault(thread_id, asyncio.Lock()):
                stream_iter = graph.astream(**kwargs, stream_mode="custom", subgraphs=True)
                keepalive_s = get_settings().server.sse_keepalive_seconds
                next_event: asyncio.Task[Any] = asyncio.ensure_future(anext(stream_iter))
                try:
                    while True:
                        done, _ = await asyncio.wait({next_event}, timeout=keepalive_s)
                        if not done:
                            yield sse_keepalive()
                            continue
                        try:
                            # Event format: (namespace, event_data)
                            _, event_data = next_event.result()
                        except StopAsyncIteration:
                            break
                        yield model_to_sse_str(event_data)
                        next_event = asyncio.ensure_future(anext(stream_iter))
                finally:
                    if not next_event.done():
                        next_event.cancel()
                        with suppress(asyncio.CancelledError):
                            await next_event
                    with suppress(Exception):
                        await stream_iter.aclose()

        except (asyncio.CancelledError, GeneratorExit):
            # The client disconnected; there is nobody left to send error or END frames to.
            cancelled = True
            raise
        except GraphRecursionError:
            logger.exception("Supervisor hit its step limit thread_id=%s", thread_id)
            yield sse_error("The assistant could not finish. Please retry.")
        except OpenAIError:
            logger.exception("Model provider error thread_id=%s", thread_id)
            yield sse_error("The language model is unavailable. Please retry.")
        except Exception:
            logger.exception("Message generator failed thread_id=%s", thread_id)
            yield sse_error("Internal server error")
        finally:
            if not cancelled:
                yield sse_end()


@router.post(
    path="/stream",
    status_code=status.HTTP_200_OK,
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "description": "Server-Sent Events: HelpCenterSearchStarted, HelpCenterSearched, ConversationStarted, "
            "ConversationDelta, ConversationEnded, EscalationCreated, then END.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def supervisor_stream(body: SupervisorRequest, graph: GraphDep) -> StreamingResponse:
    """Send one customer message and stream the reply. Omit `thread_id` to start a new conversation;
    the new ID is returned in the `X-Thread-Id` header."""
    thread_id = str(body.thread_id or uuid4())
    kwargs = {"input": create_message_input(body), "config": build_run_config(thread_id)}
    return StreamingResponse(
        message_generator(graph, kwargs, thread_id),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, "X-Thread-Id": thread_id},
    )


@router.post("/history", response_model=ChatHistoryResponse)
async def history(body: ChatHistoryRequest, graph: GraphDep) -> ChatHistoryResponse:
    """The whole conversation, oldest first, including messages already summarized for the model."""
    snapshot = await graph.aget_state(RunnableConfig(configurable={"thread_id": str(body.thread_id)}))
    messages = (snapshot.values or {}).get("messages", [])
    return ChatHistoryResponse(messages=[langchain_to_chat_message(m) for m in messages])
