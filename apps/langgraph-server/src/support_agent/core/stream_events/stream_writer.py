from collections.abc import Callable

from langgraph.config import get_stream_writer as get_langgraph_stream_writer

from support_agent.core.stream_events.events import (
    ConversationDelta,
    ConversationEnded,
    ConversationStarted,
    EscalationCreated,
    HelpCenterSearched,
    HelpCenterSearchStarted,
)

EventUnion = (
    ConversationStarted
    | ConversationDelta
    | ConversationEnded
    | HelpCenterSearchStarted
    | HelpCenterSearched
    | EscalationCreated
)


def get_stream_writer() -> Callable[[EventUnion], None]:
    try:
        stream_writer = get_langgraph_stream_writer()
    except (RuntimeError, KeyError):
        # Outside a graph run, e.g. a tool called directly: there is no stream to write to.
        return lambda event: None

    def custom_writer(event: EventUnion) -> None:
        stream_writer(event.model_dump(mode="json"))

    return custom_writer
