from __future__ import annotations

from support_agent.config import Settings
from support_agent.utils import message_text, redact_sensitive


def test_redacts_card_numbers_and_ibans_but_not_terminal_serials():
    text = "card 4111-1111-1111-1111, iban NL91 ABNA 0417 1643 00, serial 8800-0412-7731"
    assert redact_sensitive(text) == "card [REDACTED_CARD], iban [REDACTED_IBAN], serial 8800-0412-7731"


def test_redacts_passwords_and_pins_in_english_and_dutch():
    text = "Mijn inlog is jan@example.com en wachtwoord Welkom2026!, my PIN: 4321"
    assert redact_sensitive(text) == (
        "Mijn inlog is jan@example.com en wachtwoord [REDACTED_SECRET] my PIN: [REDACTED_SECRET]"
    )


def test_message_text_joins_text_blocks():
    assert message_text([{"type": "text", "text": "a"}, {"type": "image_url"}, "b"]) == "ab"
    assert message_text(None) == ""


def test_env_overrides_nested_yaml_settings(monkeypatch):
    monkeypatch.setenv("RETRIEVAL__TOP_K", "7")
    settings = Settings()
    assert settings.retrieval.top_k == 7
    assert settings.summarization.keep_messages == 12
    assert "dbname=tebi_support" in settings.database_conninfo
