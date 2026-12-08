"""Small helpers shared across the agent, tools and HTTP layer."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

# Escalation payloads go to a human queue, so secrets the customer pasted into the chat are
# masked: card numbers (13-19 digits), IBANs, and the word after password/PIN keywords (EN/NL).
_CARD_NUMBER = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_SECRET_AFTER_KEYWORD = re.compile(
    r"(?i)\b(password|passcode|wachtwoord|pincode|pin)(\s*(?:is|=|:)?\s*)(\S+)",
)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def message_text(content: Any) -> str:
    """Plain text of a message `content`, which may be a string or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in (None, "text"):
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return "" if content is None else str(content)


def redact_sensitive(text: str) -> str:
    text = _CARD_NUMBER.sub("[REDACTED_CARD]", text)
    text = _IBAN.sub("[REDACTED_IBAN]", text)
    return _SECRET_AFTER_KEYWORD.sub(r"\1\2[REDACTED_SECRET]", text)
