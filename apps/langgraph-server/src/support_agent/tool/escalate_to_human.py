"""Hand the conversation to a Tebi colleague with a structured, ready-to-work payload."""

from __future__ import annotations

import json
import logging
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from pydantic import BaseModel, Field

from support_agent.constants import ESCALATE_TOOL_NAME
from support_agent.core.stream_events.events import EscalationCreated
from support_agent.core.stream_events.stream_writer import get_stream_writer
from support_agent.core.supervisor.state import SupervisorRuntimeContext
from support_agent.utils import redact_sensitive, utc_now_iso

logger = logging.getLogger(__name__)


class EscalationReason(StrEnum):
    ACCOUNT_SPECIFIC = "account_specific"
    DISPUTE = "dispute"
    SECURITY_OR_PRIVACY = "security_or_privacy"
    UPSET_CUSTOMER = "upset_customer"
    SERVICE_OUTAGE = "service_outage"
    HUMAN_REQUESTED = "human_requested"
    NOT_COVERED = "not_covered"


class EscalationCategory(StrEnum):
    ONBOARDING = "onboarding"
    PAYMENTS_AND_PAYOUTS = "payments_and_payouts"
    HARDWARE = "hardware"
    BILLING_AND_CONTRACT = "billing_and_contract"
    ACCOUNT_ACCESS = "account_access"
    PRIVACY = "privacy"
    TECHNICAL_ISSUE = "technical_issue"
    OTHER = "other"


class Escalation(BaseModel):
    """The payload a colleague receives."""

    ticket_id: str
    reason: EscalationReason
    category: EscalationCategory
    urgency: Literal["normal", "high"]
    summary: str
    customer_details: str | None
    conversation: list[dict[str, str]]
    created_at: str


class EscalateInput(BaseModel):
    reason: EscalationReason = Field(description="Why a person must take over.")
    category: EscalationCategory = Field(description="Team best placed to handle it.")
    summary: str = Field(min_length=5, max_length=200, description="One line a colleague can act on.")
    urgency: Literal["normal", "high"] = Field(
        default="normal", description="high only when the customer cannot trade or is very upset."
    )
    customer_details: str | None = Field(
        default=None,
        max_length=500,
        description="Details the customer gave: restaurant or ledger name, email, terminal serial, dates. "
        "Never passwords, PINs or card numbers.",
    )


def deliver_escalation(escalation: Escalation) -> None:
    """Send the escalation to the human queue. There is no helpdesk here, so it is logged as JSON."""
    logger.info("escalation.created %s", escalation.model_dump_json())


@tool(ESCALATE_TOOL_NAME, args_schema=EscalateInput, response_format="content_and_artifact")
def escalate_to_human(
    reason: EscalationReason,
    category: EscalationCategory,
    summary: str,
    runtime: ToolRuntime[SupervisorRuntimeContext],
    urgency: Literal["normal", "high"] = "normal",
    customer_details: str | None = None,
) -> tuple[str, EscalationCreated | None]:
    """Hand this conversation to a Tebi colleague, who follows up by email. Use for account-specific
    requests, disputes, security or privacy requests, upset customers, outages and explicit requests
    for a person. Returns a ticket ID to share with the customer."""
    context = runtime.context or SupervisorRuntimeContext()
    if context.escalation_ticket_id:
        return (
            f"Already escalated as {context.escalation_ticket_id}. Do not escalate again; tell the customer "
            "a colleague already has this conversation.",
            None,
        )

    escalation = Escalation(
        ticket_id=f"ESC-{uuid4().hex[:8].upper()}",
        reason=reason,
        category=category,
        urgency=urgency,
        summary=redact_sensitive(summary),
        customer_details=redact_sensitive(customer_details) if customer_details else None,
        conversation=[
            {"role": entry["role"], "content": redact_sensitive(entry["content"])} for entry in context.conversation
        ],
        created_at=utc_now_iso(),
    )
    deliver_escalation(escalation)
    event = EscalationCreated(
        ticket_id=escalation.ticket_id,
        reason=escalation.reason,
        category=escalation.category,
        urgency=escalation.urgency,
        summary=escalation.summary,
    )
    get_stream_writer()(event)
    return json.dumps({"ok": True, "ticket_id": escalation.ticket_id, "follow_up": "email"}), event
