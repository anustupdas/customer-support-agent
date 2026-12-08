"""Decide the reply language in code, so the model does not have to infer it.

The language of each customer message is detected with lingua. Very short messages
("ok", "thanks") are unreliable, so they keep the language of the conversation so far.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from lingua import Language, LanguageDetector, LanguageDetectorBuilder

from support_agent.constants import LANGUAGE_MIN_CONFIDENCE_RATIO, LANGUAGE_MIN_WORDS

logger = logging.getLogger(__name__)

# Languages Tebi customers write in. Fewer candidates means fewer confusions on short text.
SUPPORTED_LANGUAGES = (
    Language.ENGLISH,
    Language.DUTCH,
    Language.GERMAN,
    Language.FRENCH,
    Language.SPANISH,
    Language.ITALIAN,
    Language.PORTUGUESE,
)


@lru_cache
def get_language_detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_languages(*SUPPORTED_LANGUAGES).with_preloaded_language_models().build()


def detect_language(text: str) -> str | None:
    """Language name such as "English", or None when the text is too short or ambiguous to tell."""
    if len(text.split()) < LANGUAGE_MIN_WORDS:
        return None
    try:
        confidence_values = get_language_detector().compute_language_confidence_values(text)
    except Exception:
        logger.exception("Language detection failed")
        return None
    if len(confidence_values) < 2:
        return None
    top, runner_up = confidence_values[0], confidence_values[1]
    if top.value < LANGUAGE_MIN_CONFIDENCE_RATIO * runner_up.value:
        return None
    return top.language.name.capitalize()


def resolve_reply_language(latest_message: str, previous_language: str | None) -> str | None:
    return detect_language(latest_message) or previous_language


def build_language_instruction(language: str) -> str:
    return (
        f"The customer's latest message is in {language}. Write your entire reply in {language}, "
        "including replies after a tool call. Business, street and person names do not change this. "
        "Keep Tebi product, menu and button names exactly as the help center writes them."
    )
