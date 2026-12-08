from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    """Message in a chat."""

    type: Literal["human", "ai"] = Field(description="Role of the message.")
    id: str | None = None
    content: str
    response_metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="`timestamp` (ns), and on assistant messages the tool `events` of that turn: "
        "HelpCenterSearched and EscalationCreated.",
    )


class ChatHistoryResponse(BaseModel):
    messages: list[ChatMessage]
