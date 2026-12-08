from typing import Any, NotRequired

from langchain_core.messages import AnyMessage
from langgraph.graph import MessagesState
from pydantic import BaseModel, Field


class SupervisorGraphState(MessagesState):
    """`messages` is the conversation as the customer saw it: history and escalations read it.
    `model_context_messages` is what the model sees; summarization compresses it."""

    model_context_messages: NotRequired[list[AnyMessage]]
    model_context_transcript_count: NotRequired[int]
    escalation: NotRequired[dict[str, Any] | None]
    language: NotRequired[str | None]


class SupervisorRuntimeContext(BaseModel):
    """Per-turn data for the agent's middleware and tools, read from `runtime.context`."""

    conversation: list[dict[str, str]] = Field(default_factory=list)
    escalation_ticket_id: str | None = None
    language_instruction: str | None = None
