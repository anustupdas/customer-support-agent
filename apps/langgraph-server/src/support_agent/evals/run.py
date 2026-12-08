"""Run the supervisor evals and print a pass/fail report. Exits 1 if any score fails.

Usage:
    uv run python -m support_agent.evals.run                     # Langfuse dataset if reachable, else the local file
    uv run python -m support_agent.evals.run --source local      # never touches the Langfuse dataset
    uv run python -m support_agent.evals.run --source langfuse --run-name prompt-v3

The local mode needs only Postgres (with ingested chunks) and an OpenAI key. With Langfuse keys set,
every conversation is also traced; the langfuse mode records a dataset run with scores attached.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import logging
import sys
import textwrap
from dataclasses import dataclass, field
from typing import Any

from langfuse import Evaluation

from support_agent.config import Settings, get_settings
from support_agent.core.db import close_pools
from support_agent.core.langfuse_client import flush_langfuse, initialize_langfuse
from support_agent.core.language_utils import get_language_detector
from support_agent.core.supervisor.constants import PROMPT_NAME
from support_agent.evals.constants import EXPERIMENT_NAME, JUDGE_PROMPT_NAME
from support_agent.evals.dataset import EvalDataset, item_id, load_local_dataset
from support_agent.evals.evaluators import EVALUATORS
from support_agent.evals.task import run_conversation
from support_agent.prompt.loader import load_prompt
from support_agent.utils import configure_logging

logger = logging.getLogger(__name__)

_RULE = "─" * 72
# Metrics the evaluators can emit, in report order. Any other name is appended.
_METRIC_ORDER = (
    "escalation_decision",
    "escalation_category",
    "expected_sources",
    "citations_grounded",
    "single_clarifying_question",
    "reply_language",
    "grounded_answer_quality",
)


@dataclass
class ItemReport:
    item_id: str
    evaluations: list[Evaluation] = field(default_factory=list)
    reply: str = ""
    error: str | None = None

    @property
    def passed(self) -> bool:
        return self.error is None and bool(self.evaluations) and all(e.value == 1.0 for e in self.evaluations)


async def _evaluate(item: dict[str, Any], output: dict[str, Any]) -> list[Evaluation]:
    """Mirror the Langfuse runner: a failing evaluator is logged and skipped, not fatal."""
    evaluations: list[Evaluation] = []
    for evaluator in EVALUATORS:
        try:
            result = evaluator(
                input=item["input"],
                output=output,
                expected_output=item["expected_output"],
                metadata=item.get("metadata"),
            )
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            logger.exception("Evaluator %s failed on %s", evaluator.__name__, item["id"])
            evaluations.append(Evaluation(name=evaluator.__name__, value=0.0, comment=f"evaluator error: {exc}"))
            continue
        evaluations.extend(result if isinstance(result, list) else [result])
    return evaluations


async def run_local(dataset: EvalDataset, max_concurrency: int) -> list[ItemReport]:
    semaphore = asyncio.Semaphore(max_concurrency)

    async def run_item(item: dict[str, Any]) -> ItemReport:
        async with semaphore:
            try:
                output = await run_conversation(item=item)
            except Exception as exc:
                logger.exception("Item %s failed", item["id"])
                return ItemReport(item["id"], error=f"{type(exc).__name__}: {exc}")
            return ItemReport(item["id"], await _evaluate(item, output), reply=output["reply"])

    try:
        return list(await asyncio.gather(*(run_item(item) for item in dataset.items)))
    finally:
        await close_pools()


def run_metadata() -> dict[str, str]:
    """Which prompt versions and models produced this run, so dataset runs can be compared."""
    metadata: dict[str, str] = {}
    for key, name in (("supervisor", PROMPT_NAME), ("judge", JUDGE_PROMPT_NAME)):
        prompt = load_prompt(name)
        metadata[f"{key}_prompt"] = f"{name} v{prompt.version}" if prompt.version else f"{name} (local fallback)"
        metadata[f"{key}_model"] = prompt.model_config.model
    return metadata


def run_on_langfuse(dataset: Any, *, run_name: str | None, settings: Settings) -> list[ItemReport]:
    result = dataset.run_experiment(
        name=EXPERIMENT_NAME,
        run_name=run_name,
        description="Supervisor end-to-end evals",
        task=run_conversation,
        evaluators=EVALUATORS,
        max_concurrency=settings.evals.max_concurrency,
        metadata=run_metadata(),
    )
    if result.dataset_run_url:
        logger.info("Langfuse dataset run: %s", result.dataset_run_url)
    reports = {
        item_id(r.item): ItemReport(item_id(r.item), list(r.evaluations), reply=(r.output or {}).get("reply", ""))
        for r in result.item_results
    }
    # The SDK drops items whose task raised; report them instead of letting them vanish.
    return [
        reports.get(item_id(item)) or ItemReport(item_id(item), error="task failed, see the log above")
        for item in dataset.items
    ]


def resolve_source(requested: str, settings: Settings, langfuse: Any | None) -> tuple[str, Any]:
    if requested in ("auto", "langfuse"):
        if langfuse is not None:
            try:
                return "langfuse", langfuse.get_dataset(settings.evals.dataset_name)
            except Exception as exc:
                if requested == "langfuse":
                    raise RuntimeError(f"Langfuse dataset {settings.evals.dataset_name!r} unavailable: {exc}") from exc
                logger.info("Langfuse dataset %s not found; using the local file", settings.evals.dataset_name)
        elif requested == "langfuse":
            raise RuntimeError("--source langfuse needs langfuse.enabled and the LANGFUSE_* keys")
    return "local", load_local_dataset(settings.evals.dataset_path)


def metric_scores(reports: list[ItemReport]) -> dict[str, tuple[float, int, int]]:
    """Each metric's dataset score in [0, 1], plus how many of its checks passed.

    A metric that only some cases produce is averaged over those cases."""
    values: dict[str, list[float]] = {}
    for evaluation in (e for report in reports for e in report.evaluations):
        values.setdefault(evaluation.name, []).append(float(evaluation.value))
    ordered = [name for name in _METRIC_ORDER if name in values]
    ordered += [name for name in values if name not in ordered]
    return {
        name: (sum(scores) / len(scores), sum(score == 1.0 for score in scores), len(scores))
        for name in ordered
        if (scores := values[name])
    }


def format_report(reports: list[ItemReport]) -> str:
    blocks: list[str] = []
    for report in reports:
        lines = [f"{'PASS' if report.passed else 'FAIL'}  {report.item_id}", _RULE]
        if report.error:
            lines.append(f"  error   {report.error}")
        for evaluation in report.evaluations:
            lines.append(f"  {evaluation.name:<28} {float(evaluation.value):4.1f}")
            for wrapped in textwrap.wrap(evaluation.comment or "", width=66):
                lines.append(f"    {wrapped}")
        if not report.passed and report.reply:
            lines.append("  reply")
            lines.extend(f"    {line}" for line in report.reply.splitlines())
        blocks.append("\n".join(lines))

    scores = metric_scores(reports)
    summary = [_RULE, "Dataset scores", f"  {'metric':<28} {'score':>6}  {'passed':>7}"]
    for name, (score, passed, total) in scores.items():
        summary.append(f"  {name:<28} {score:6.2f}  {passed:>3}/{total}")
    recorded = [e for report in reports for e in report.evaluations]
    overall = sum(float(e.value) for e in recorded) / len(recorded) if recorded else 0.0
    item_passes = sum(report.passed for report in reports)
    summary.append(_RULE)
    summary.append(f"  {'overall':<28} {overall:6.2f}  {item_passes:>3}/{len(reports)} items")
    blocks.append("\n".join(summary))
    return "\n\n".join(blocks) + "\n"


def print_report(reports: list[ItemReport]) -> None:
    print(format_report(reports), end="")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Tebi support agent evals.")
    parser.add_argument("--source", choices=("auto", "local", "langfuse"), default="auto")
    parser.add_argument("--run-name", help="Langfuse dataset run name (default: experiment name + timestamp)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    configure_logging("WARNING")
    logger.setLevel(logging.INFO)
    langfuse = initialize_langfuse(settings)
    get_language_detector()
    try:
        source, dataset = resolve_source(args.source, settings, langfuse)
        count = len(dataset.items)
        logger.info("Running %d eval item(s) from the %s dataset", count, source)
        if source == "langfuse":
            reports = run_on_langfuse(dataset, run_name=args.run_name, settings=settings)
        else:
            reports = asyncio.run(run_local(dataset, settings.evals.max_concurrency))
    except Exception as exc:
        logger.error("Eval run failed: %s", exc)
        return 1
    finally:
        flush_langfuse()
    print_report(reports)
    return 0 if all(r.passed for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
