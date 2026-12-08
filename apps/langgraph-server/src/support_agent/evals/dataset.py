"""The eval dataset: a local JSON file whose items use Langfuse's dataset item shape
(`id`, `input`, `expected_output`, `metadata`), so it uploads to Langfuse unchanged."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class DatasetError(ValueError):
    """The local dataset file is missing or malformed."""


@dataclass(frozen=True)
class EvalDataset:
    name: str
    description: str
    items: list[dict[str, Any]]


def load_local_dataset(path: Path) -> EvalDataset:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise DatasetError(f"Eval dataset not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise DatasetError(f"Eval dataset is not valid JSON: {path}: {exc}") from exc

    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        raise DatasetError(f"Eval dataset has no items: {path}")
    seen: set[str] = set()
    for index, item in enumerate(items):
        _validate_item(item, index)
        if item["id"] in seen:
            raise DatasetError(f"Duplicate item id {item['id']!r}")
        seen.add(item["id"])
    return EvalDataset(
        name=str(raw.get("name") or path.stem),
        description=str(raw.get("description") or ""),
        items=items,
    )


def item_field(item: Any, field: str) -> Any:
    """Read a field from a local item (dict) or a Langfuse `DatasetItem` (object)."""
    return item.get(field) if isinstance(item, dict) else getattr(item, field, None)


def item_id(item: Any) -> str:
    return str(item_field(item, "id"))


def _validate_item(item: Any, index: int) -> None:
    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
        raise DatasetError(f"Item {index} needs a non-empty string id")
    messages = (item.get("input") or {}).get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, str) and m.strip() for m in messages):
        raise DatasetError(f"Item {item['id']!r}: input.messages must be a non-empty list of strings")
    expected = item.get("expected_output")
    if not isinstance(expected, dict) or "should_escalate" not in expected or not expected.get("criteria"):
        raise DatasetError(f"Item {item['id']!r}: expected_output needs should_escalate and criteria")
