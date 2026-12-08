"""Upload the local eval dataset to Langfuse. Safe to re-run: items are upserted by id.

Usage: uv run python -m support_agent.evals.upload_dataset
"""

from __future__ import annotations

import logging
import sys

from support_agent.config import get_settings
from support_agent.core.langfuse_client import flush_langfuse, initialize_langfuse
from support_agent.evals.dataset import load_local_dataset

logger = logging.getLogger(__name__)


def upload_dataset() -> int:
    settings = get_settings()
    langfuse = initialize_langfuse(settings)
    if langfuse is None:
        raise RuntimeError("Langfuse is not configured: set langfuse.enabled and the LANGFUSE_* keys")
    dataset = load_local_dataset(settings.evals.dataset_path)
    name = settings.evals.dataset_name

    try:
        langfuse.get_dataset(name)
        logger.info("Dataset %s exists; upserting items", name)
    except Exception:
        langfuse.create_dataset(name=name, description=dataset.description)
        logger.info("Created dataset %s", name)

    for item in dataset.items:
        langfuse.create_dataset_item(
            dataset_name=name,
            id=item["id"],
            input=item["input"],
            expected_output=item["expected_output"],
            metadata=item.get("metadata"),
        )
    flush_langfuse()
    return len(dataset.items)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        count = upload_dataset()
    except Exception as exc:
        logger.error("Dataset upload failed: %s", exc)
        return 1
    logger.info("Uploaded %d item(s)", count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
