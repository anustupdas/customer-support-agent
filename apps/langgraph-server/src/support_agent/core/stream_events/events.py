from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ConversationStarted(BaseModel):
    type: Literal["ConversationStarted"] = "ConversationStarted"
    id: UUID


class ConversationDelta(BaseModel):
    type: Literal["ConversationDelta"] = "ConversationDelta"
    id: UUID
    content: str


class ConversationEnded(BaseModel):
    type: Literal["ConversationEnded"] = "ConversationEnded"
    id: UUID


class SearchSource(BaseModel):
    title: str
    heading: str | None = None
    url: str


class HelpCenterSearchStarted(BaseModel):
    type: Literal["HelpCenterSearchStarted"] = "HelpCenterSearchStarted"
    id: UUID
    query: str


class HelpCenterSearched(BaseModel):
    type: Literal["HelpCenterSearched"] = "HelpCenterSearched"
    id: UUID
    query: str
    ok: bool
    sources: list[SearchSource] = Field(default_factory=list)


class EscalationCreated(BaseModel):
    type: Literal["EscalationCreated"] = "EscalationCreated"
    ticket_id: str
    reason: str
    category: str
    urgency: str
    summary: str
