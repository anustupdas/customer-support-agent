import json
from typing import Any

from langchain_core.messages import AnyMessage

from support_agent.http_server.schema.response.chat_history_response import ChatMessage
from support_agent.utils import message_text

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def model_to_sse_str(event: dict[str, Any]) -> str:
    """Convert model to Server-Sent Events (SSE) format."""
    event_type = event["type"]
    data = json.dumps(event, ensure_ascii=False)
    return f"event: {event_type}\ndata: {data}\n\n"


def sse_keepalive() -> str:
    """SSE comment: EventSource clients ignore it, proxies and load balancers see traffic."""
    return ": keepalive\n\n"


def sse_error(message: str) -> str:
    return f"event: error\ndata: {json.dumps({'type': 'error', 'content': message})}\n\n"


def sse_end() -> str:
    return "event: END\ndata: [DONE]\n\n"


def langchain_to_chat_message(message: AnyMessage) -> ChatMessage:
    return ChatMessage(
        type="human" if message.type == "human" else "ai",
        id=message.id,
        content=message_text(message.content),
        response_metadata=dict(message.response_metadata or {}),
    )
