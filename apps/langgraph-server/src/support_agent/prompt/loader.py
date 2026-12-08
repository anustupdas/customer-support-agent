"""Load a chat prompt and the model config stored with it.

Resolution: Langfuse (when enabled, using the configured label) and then the local
fallback in `fallback_prompts/`. Both use the Langfuse chat-prompt shape: a list of
messages with `{{variable}}` placeholders plus `config.model_config`.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from support_agent.config import get_settings
from support_agent.core.langfuse_client import get_langfuse
from support_agent.prompt.registry import PROMPT_REGISTRY

logger = logging.getLogger(__name__)

_VARIABLE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
# name -> (expiry, prompt). A stored None means the last fetch failed; remembering it
# stops every model call from waiting out the Langfuse timeout during an outage.
_cache: dict[str, tuple[float, ChatPrompt | None]] = {}


class PromptError(RuntimeError):
    """A prompt is missing, malformed, or compiled without its variables."""


@dataclass(frozen=True)
class ModelConfig:
    model_provider: str
    model: str
    model_args: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_prompt_config(cls, config: Any, prompt_name: str) -> ModelConfig:
        raw = config.get("model_config") if isinstance(config, dict) else None
        if not isinstance(raw, dict) or not raw.get("model_provider") or not raw.get("model"):
            raise PromptError(f"Prompt {prompt_name} has no model_config with model_provider and model")
        return cls(
            model_provider=str(raw["model_provider"]),
            model=str(raw["model"]),
            model_args=dict(raw.get("model_args") or {}),
        )


@dataclass(frozen=True)
class ChatPrompt:
    name: str
    messages: list[dict[str, str]]
    model_config: ModelConfig
    source: Literal["langfuse", "fallback"]
    version: int | None = None
    langfuse_prompt: Any = field(default=None, compare=False, repr=False)

    @property
    def variables(self) -> set[str]:
        return {name for message in self.messages for name in _VARIABLE.findall(message["content"])}

    def compile_system(self, **variables: Any) -> str:
        """The system message with every `{{variable}}` filled in."""
        system = next((message for message in self.compile_messages(**variables) if message[0] == "system"), None)
        if system is None:
            raise PromptError(f"Prompt {self.name} has no system message")
        return system[1]

    def compile_messages(self, **variables: Any) -> list[tuple[str, str]]:
        """Every message as `(role, content)` with its `{{variable}}`s filled in."""
        missing = self.variables - variables.keys()
        if missing:
            raise PromptError(f"Prompt {self.name} is missing variables: {sorted(missing)}")
        return [
            (message["role"], _VARIABLE.sub(lambda match: str(variables[match.group(1)]), message["content"]))
            for message in self.messages
        ]


def clear_prompt_cache() -> None:
    _cache.clear()


def load_prompt(name: str) -> ChatPrompt:
    if name not in PROMPT_REGISTRY:
        raise PromptError(f"Unknown prompt {name!r}; add it to PROMPT_REGISTRY")
    return _load_from_langfuse(name) or load_fallback_prompt(name)


def load_fallback_prompt(name: str) -> ChatPrompt:
    data = PROMPT_REGISTRY[name]
    return ChatPrompt(
        name=name,
        messages=_parse_messages(data.get("prompt"), name),
        model_config=ModelConfig.from_prompt_config(data.get("config"), name),
        source="fallback",
    )


def _load_from_langfuse(name: str) -> ChatPrompt | None:
    langfuse = get_langfuse()
    if langfuse is None:
        return None
    cached = _cache.get(name)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]

    settings = get_settings().langfuse
    try:
        prompt = langfuse.get_prompt(
            name,
            type="chat",
            label=settings.prompt_label,
            cache_ttl_seconds=settings.prompt_cache_ttl_seconds,
            max_retries=1,
        )
        loaded = ChatPrompt(
            name=name,
            messages=_parse_messages(prompt.prompt, name),
            model_config=ModelConfig.from_prompt_config(prompt.config, name),
            source="langfuse",
            version=prompt.version,
            langfuse_prompt=prompt,
        )
    except Exception:
        # Prompt management must never take the agent down: the local copy is always valid.
        logger.warning("Langfuse prompt %s unavailable; using local fallback", name, exc_info=True)
        loaded = None
    if settings.prompt_cache_ttl_seconds > 0:
        _cache[name] = (time.monotonic() + settings.prompt_cache_ttl_seconds, loaded)
    return loaded


def _parse_messages(raw: Any, name: str) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise PromptError(f"Prompt {name} must be a list of chat messages")
    messages = [
        {"role": str(item["role"]), "content": str(item["content"])}
        for item in raw
        if isinstance(item, dict) and item.get("role") and item.get("content")
    ]
    if not messages:
        raise PromptError(f"Prompt {name} has no chat messages")
    return messages
