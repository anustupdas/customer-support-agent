from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from support_agent.constants import MAX_MESSAGE_CHARS


class SupervisorRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    thread_id: UUID | None = Field(default=None, description="Omit to start a new conversation.")

    @field_validator("message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message must not be blank")
        return value
