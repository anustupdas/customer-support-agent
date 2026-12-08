from __future__ import annotations

import pytest

from support_agent.core.language_utils import build_language_instruction, detect_language, resolve_reply_language


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("I want to dispute the fees on our invoice. Restaurant: Bistro Noordzee, ledger Noordzee BV.", "English"),
        ("How do I split a bill between guests?", "English"),
        ("Can I split the bill?", "English"),
        ("Hoe kan ik een betaling terugboeken?", "Dutch"),
        ("Waar vind ik de knop?", "Dutch"),
        ("Wie kann ich eine Zahlung erstatten?", "German"),
    ],
)
def test_detects_full_sentences_despite_dutch_names(text, language):
    assert detect_language(text) == language


@pytest.mark.parametrize("text", ["ok", "bedankt", "hello??", "123", "", "Bistro Noordzee payout missing"])
def test_short_messages_are_not_guessed(text):
    assert detect_language(text) is None


def test_short_message_keeps_the_conversation_language():
    assert resolve_reply_language("ok", "Dutch") == "Dutch"
    assert resolve_reply_language("Can I split the bill by product?", "Dutch") == "English"
    assert resolve_reply_language("ok", None) is None


def test_instruction_names_the_language():
    assert "entire reply in English" in build_language_instruction("English")
