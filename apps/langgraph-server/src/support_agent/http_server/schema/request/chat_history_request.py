from uuid import UUID

from pydantic import BaseModel


class ChatHistoryRequest(BaseModel):
    thread_id: UUID
