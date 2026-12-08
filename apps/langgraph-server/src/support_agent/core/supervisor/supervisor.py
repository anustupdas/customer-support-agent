"""The supervisor graph: one node that runs the ReAct support agent and streams its reply."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from time import time_ns
from typing import Any
from uuid import UUID, uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest, SummarizationMiddleware, ToolCallLimitMiddleware, dynamic_prompt
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Checkpointer

from support_agent.config import Settings, get_settings
from support_agent.constants import ESCALATE_TOOL_NAME, SEARCH_TOOL_NAME
from support_agent.core.language_utils import build_language_instruction, resolve_reply_language
from support_agent.core.stream_events.events import ConversationDelta, ConversationEnded, ConversationStarted
from support_agent.core.stream_events.stream_writer import get_stream_writer
from support_agent.core.supervisor.constants import (
    AGENT_NAME,
    PROMPT_NAME,
    SUPERVISOR_GRAPH_NAME,
    SUPERVISOR_REACT_RUN_NAME,
    SUPERVISOR_SUMMARIZATION_PROMPT,
    SUPERVISOR_SUMMARIZATION_RUN_NAME,
)
from support_agent.core.supervisor.state import SupervisorGraphState, SupervisorRuntimeContext
from support_agent.prompt.loader import ModelConfig, load_prompt
from support_agent.tool.escalate_to_human import escalate_to_human
from support_agent.tool.help_center_search import help_center_search_tool
from support_agent.utils import message_text

logger = logging.getLogger(__name__)


class ConfigurationError(RuntimeError):
    """Required configuration, such as the OpenAI key, is missing."""


def build_chat_model(model_config: ModelConfig, settings: Settings) -> BaseChatModel:
    api_key = settings.openai_api_key.get_secret_value()
    if model_config.model_provider == "openai" and not api_key:
        raise ConfigurationError("OPENAI_API_KEY is not set; add it to .env")
    return init_chat_model(
        model_config.model,
        model_provider=model_config.model_provider,
        api_key=api_key,
        timeout=settings.agent.llm_timeout_seconds,
        max_retries=settings.agent.llm_max_retries,
        **model_config.model_args,
    )


def _build_supervisor_summarization_middleware(
    summary_model: BaseChatModel, settings: Settings
) -> SummarizationMiddleware | None:
    if not settings.summarization.enabled:
        return None
    model: Any = summary_model.with_config(
        {"run_name": SUPERVISOR_SUMMARIZATION_RUN_NAME, "tags": ["summarization_middleware"]}
    )
    return SummarizationMiddleware(
        model=model,
        trigger=("messages", settings.summarization.trigger_messages),
        keep=("messages", settings.summarization.keep_messages),
        trim_tokens_to_summarize=settings.summarization.trim_tokens,
        summary_prompt=SUPERVISOR_SUMMARIZATION_PROMPT,
    )


def _render_dynamic_context_prompt(base_system_prompt: str, runtime_context: SupervisorRuntimeContext | None) -> str:
    """Append per-turn sections last, where the model reads them right before answering."""
    if runtime_context is None or not runtime_context.language_instruction:
        return base_system_prompt
    return f"{base_system_prompt}\n\n## Language Policy\n{runtime_context.language_instruction}"


def build_supervisor_agent(
    *,
    model: BaseChatModel | None = None,
    summary_model: BaseChatModel | None = None,
    settings: Settings | None = None,
) -> Any:
    """The ReAct agent behind the supervisor node. `model` and `summary_model` default to the
    model configured on the supervisor prompt."""
    settings = settings or get_settings()
    if model is None or summary_model is None:
        configured = build_chat_model(load_prompt(PROMPT_NAME).model_config, settings)
        model = model or configured
        summary_model = summary_model or configured
    max_searches = settings.agent.max_searches_per_turn

    @dynamic_prompt
    def supervisor_prompt(request: ModelRequest) -> str:
        # Loaded on every model call. The loader caches a fetch, including a failure, for the
        # prompt TTL, so a prompt edit applies without a restart and an outage falls back once.
        base_system_prompt = load_prompt(PROMPT_NAME).compile_system(max_searches_per_turn=max_searches)
        return _render_dynamic_context_prompt(base_system_prompt, request.runtime.context)

    agent: Any = create_agent(
        model=model,
        tools=[help_center_search_tool, escalate_to_human],
        middleware=[
            supervisor_prompt,
            ToolCallLimitMiddleware(tool_name=SEARCH_TOOL_NAME, run_limit=max_searches),
            ToolCallLimitMiddleware(tool_name=ESCALATE_TOOL_NAME, run_limit=1),
        ],
        context_schema=SupervisorRuntimeContext,
        name=AGENT_NAME,
    )
    agent._summarization_middleware = _build_supervisor_summarization_middleware(summary_model, settings)
    return agent


def _finalize_conversation_segment(
    *,
    stream_writer: Callable,
    event_id: UUID | None,
    content: str,
    conversation_messages: list[AIMessage],
) -> tuple[UUID | None, str]:
    """Close the active streamed conversation segment and persist it for chat history."""
    if event_id is None or not content:
        return None, ""

    stream_writer(ConversationEnded(id=event_id))
    conversation_messages.append(
        AIMessage(
            id=str(event_id),
            content=content,
            response_metadata={"stream_type": ["content"], "timestamp": time_ns()},
        )
    )
    return None, ""


def _handle_chat_model_stream(
    event: dict[str, Any],
    active_tool_calls: int,
    stream_writer: Callable,
    event_id: UUID | None,
    content: str,
) -> tuple[UUID | None, str]:
    """Forward supervisor tokens as ConversationDelta; ConversationStarted goes out with the first one."""
    if active_tool_calls > 0:
        return event_id, content

    chunk = message_text(event["data"]["chunk"].content)
    if not chunk:
        return event_id, content
    if event_id is None:
        event_id = uuid4()
        stream_writer(ConversationStarted(id=event_id))
    stream_writer(ConversationDelta(id=event_id, content=chunk))
    return event_id, content + chunk


def _collect_and_cleanup_events(message_list: list[Any]) -> list[dict[str, Any]]:
    """Tool artifacts (stream events) from the agent's final messages, oldest first."""
    events: list[dict[str, Any]] = []
    for msg in message_list:
        if getattr(msg, "type", None) != "tool":
            continue
        artifact = getattr(msg, "artifact", None)
        if artifact is None:
            continue
        try:
            event = artifact.model_dump(mode="json") if hasattr(artifact, "model_dump") else dict(artifact)
        except Exception:
            logger.exception("Failed to collect artifact from tool message %s", getattr(msg, "name", None))
            continue
        event.setdefault("timestamp", time_ns())
        events.append(event)

    events.sort(key=lambda event: event["timestamp"])
    return events


def _build_model_context_messages(state: SupervisorGraphState) -> list[AnyMessage]:
    transcript_messages = list(state["messages"])
    model_context_messages = state.get("model_context_messages")
    transcript_count = state.get("model_context_transcript_count")

    if (
        model_context_messages is None
        or transcript_count is None
        or transcript_count < 0
        or transcript_count > len(transcript_messages)
    ):
        return transcript_messages

    return [*model_context_messages, *transcript_messages[transcript_count:]]


async def _summarize_model_context_messages(
    messages: list[AnyMessage],
    summarization_middleware: Any | None,
) -> list[AnyMessage]:
    if summarization_middleware is None:
        return messages

    abefore_model = getattr(summarization_middleware, "abefore_model", None)
    if not callable(abefore_model):
        return messages

    try:
        raw_update = abefore_model({"messages": list(messages)}, Runtime())
        if not inspect.isawaitable(raw_update):
            return messages
        update = await raw_update
    except Exception:
        logger.exception("Supervisor model-context summarization failed; continuing with unsummarized messages")
        return messages

    updated_messages = (update or {}).get("messages")
    if not isinstance(updated_messages, list):
        return messages

    filtered_messages = [message for message in updated_messages if not isinstance(message, RemoveMessage)]
    if not filtered_messages:
        logger.warning("Supervisor model-context summarization retained no messages; continuing unsummarized")
        return messages

    return filtered_messages


def _conversation_so_far(messages: list[AnyMessage]) -> list[dict[str, str]]:
    conversation = []
    for message in messages:
        text = message_text(message.content).strip()
        if isinstance(message, HumanMessage) and text:
            conversation.append({"role": "user", "content": text})
        elif isinstance(message, AIMessage) and text:
            conversation.append({"role": "assistant", "content": text})
    return conversation


def _latest_customer_text(messages: list[AnyMessage]) -> str:
    latest = next((message for message in reversed(messages) if isinstance(message, HumanMessage)), None)
    return message_text(latest.content) if latest is not None else ""


async def supervisor_agent_node(state: SupervisorGraphState, supervisor_agent: Any) -> dict[str, Any]:
    """
    Stream supervisor events

    Behaviour:
    - ConversationStarted is emitted only when the first ConversationDelta is about to be sent.
    - ConversationEnded is emitted whenever a streamed conversation segment finishes.
      Tool execution can therefore split a single supervisor turn into multiple assistant messages.
    - Tool artifacts (search results, escalations) are stored on the last assistant message as
      `response_metadata["events"]`, so the chat history can render them.
    """
    config = get_config()
    stream_writer = get_stream_writer()

    model_context_messages = _build_model_context_messages(state)
    summarization_middleware = getattr(supervisor_agent, "_summarization_middleware", None)
    model_context_messages = await _summarize_model_context_messages(model_context_messages, summarization_middleware)

    language = resolve_reply_language(_latest_customer_text(state["messages"]), state.get("language"))

    # Link the model calls to the Langfuse prompt version they used.
    metadata = dict(config.get("metadata") or {})
    metadata["reply_language"] = language
    langfuse_prompt = load_prompt(PROMPT_NAME).langfuse_prompt
    if langfuse_prompt is not None:
        metadata["langfuse_prompt"] = langfuse_prompt
    config = RunnableConfig(**{**config, "metadata": metadata, "run_name": SUPERVISOR_REACT_RUN_NAME})

    runtime_context = SupervisorRuntimeContext(
        conversation=_conversation_so_far(state["messages"]),
        escalation_ticket_id=(state.get("escalation") or {}).get("ticket_id"),
        language_instruction=build_language_instruction(language) if language else None,
    )

    event_id: UUID | None = None
    supervisor_content = ""
    conversation_messages: list[AIMessage] = []
    last_chain_messages: list[Any] = []
    active_tool_calls = 0

    async for event in supervisor_agent.astream_events(
        input={"messages": model_context_messages},
        config=config,
        context=runtime_context,
        version="v2",
    ):
        if event["event"] == "on_tool_start":
            event_id, supervisor_content = _finalize_conversation_segment(
                stream_writer=stream_writer,
                event_id=event_id,
                content=supervisor_content,
                conversation_messages=conversation_messages,
            )
            active_tool_calls += 1
        elif event["event"] == "on_tool_end":
            active_tool_calls = max(0, active_tool_calls - 1)
        elif event["event"] == "on_chat_model_stream":
            event_id, supervisor_content = _handle_chat_model_stream(
                event, active_tool_calls, stream_writer, event_id, supervisor_content
            )
        elif event["event"] == "on_chain_end" and event["name"] == SUPERVISOR_REACT_RUN_NAME:
            output = (event.get("data") or {}).get("output") or {}
            last_chain_messages = output.get("messages") or []

    _finalize_conversation_segment(
        stream_writer=stream_writer,
        event_id=event_id,
        content=supervisor_content,
        conversation_messages=conversation_messages,
    )

    events = _collect_and_cleanup_events(last_chain_messages)
    if not conversation_messages:
        logger.warning("Supervisor turn ended without a streamed reply")
        conversation_messages = [AIMessage(content="", response_metadata={"timestamp": time_ns()})]
    if events:
        last_message = conversation_messages[-1]
        conversation_messages[-1] = AIMessage(
            id=last_message.id,
            content=last_message.content,
            response_metadata={
                "events": events,
                "stream_type": ["content", "response_metadata"],
                "timestamp": last_message.response_metadata["timestamp"],
            },
        )

    update: dict[str, Any] = {
        "messages": conversation_messages,
        "model_context_messages": [*model_context_messages, *conversation_messages],
        "model_context_transcript_count": len(state["messages"]) + len(conversation_messages),
        "language": language,
    }
    escalation = next((event for event in events if event.get("type") == "EscalationCreated"), None)
    if escalation is not None:
        update["escalation"] = escalation
    return update


def build_supervisor_graph(*, checkpointer: Checkpointer, supervisor_agent: Any | None = None) -> CompiledStateGraph:
    """`supervisor_agent` lets tests inject an agent built on scripted models."""
    agent = supervisor_agent if supervisor_agent is not None else build_supervisor_agent()

    async def supervisor_node(state: SupervisorGraphState) -> dict[str, Any]:
        return await supervisor_agent_node(state, agent)

    graph = StateGraph(SupervisorGraphState)
    graph.add_node(AGENT_NAME, supervisor_node)
    graph.add_edge(START, AGENT_NAME)
    graph.add_edge(AGENT_NAME, END)

    compiled = graph.compile(checkpointer=checkpointer)
    compiled.name = SUPERVISOR_GRAPH_NAME
    return compiled
