"""Upload the local fallback prompts to Langfuse as a new version.

Usage: uv run python -m support_agent.prompt.upload [PROMPT_NAME ...]   (default: every prompt)
"""

from __future__ import annotations

import logging
import sys

from support_agent.config import get_settings
from support_agent.core.langfuse_client import flush_langfuse, initialize_langfuse
from support_agent.prompt.registry import PROMPT_REGISTRY

logger = logging.getLogger(__name__)


def upload_prompts(names: list[str] | None = None) -> int:
    unknown = set(names or []) - PROMPT_REGISTRY.keys()
    if unknown:
        raise ValueError(f"Unknown prompt(s) {sorted(unknown)}; known: {sorted(PROMPT_REGISTRY)}")
    selected = names or list(PROMPT_REGISTRY)
    settings = get_settings()
    langfuse = initialize_langfuse(settings)
    if langfuse is None:
        raise RuntimeError("Langfuse is not configured: set langfuse.enabled and the LANGFUSE_* keys")
    for name in selected:
        data = PROMPT_REGISTRY[name]
        langfuse.create_prompt(
            name=name,
            type="chat",
            prompt=data["prompt"],
            config=data.get("config") or {},
            labels=[settings.langfuse.prompt_label],
        )
        logger.info("Uploaded prompt %s with label %s", name, settings.langfuse.prompt_label)
    flush_langfuse()
    return len(selected)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        count = upload_prompts(sys.argv[1:] if argv is None else argv)
    except Exception as exc:
        logger.error("Prompt upload failed: %s", exc)
        return 1
    logger.info("Uploaded %d prompt(s)", count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
