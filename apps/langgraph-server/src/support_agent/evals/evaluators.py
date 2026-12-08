"""Scores for one replayed conversation. Each evaluator has the Langfuse experiment signature
(`input`, `output`, `expected_output`, ...) and returns `Evaluation`s with a value of 1.0 (pass)
or 0.0 (fail), so the same functions score local runs and Langfuse dataset runs.

Deterministic checks cover what the code can verify (tool calls, cited URLs, question count,
language); one LLM judge covers what it cannot: is every claim backed by the retrieved passages,
and does the reply do what this case needs."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from langchain_core.runnables import Runnable
from langfuse import Evaluation
from pydantic import BaseModel, Field

from support_agent.config import get_settings
from support_agent.core.language_utils import detect_language
from support_agent.core.supervisor.supervisor import build_chat_model
from support_agent.evals.constants import JUDGE_PROMPT_NAME
from support_agent.prompt.loader import ChatPrompt, load_prompt


def _score(name: str, passed: bool, comment: str) -> Evaluation:
    return Evaluation(name=name, value=1.0 if passed else 0.0, comment=comment)


def escalation_evaluator(*, output: dict[str, Any], expected_output: dict[str, Any], **_: Any) -> list[Evaluation]:
    escalation = output.get("escalation")
    should = bool(expected_output["should_escalate"])
    scores = [
        _score(
            "escalation_decision",
            (escalation is not None) == should,
            f"expected {'an' if should else 'no'} escalation, got "
            + (f"{escalation['reason']}/{escalation['category']}" if escalation else "none"),
        )
    ]
    expected_category = expected_output.get("escalation_category")
    if should and expected_category:
        actual = escalation["category"] if escalation else None
        scores.append(
            _score("escalation_category", actual == expected_category, f"expected {expected_category}, got {actual}")
        )
    return scores


def citation_evaluator(*, output: dict[str, Any], expected_output: dict[str, Any], **_: Any) -> list[Evaluation]:
    cited = set(output.get("cited_urls") or [])
    expected = set(expected_output.get("sources") or [])
    if expected:
        missing = expected - cited
        scores = [_score("expected_sources", not missing, f"missing {sorted(missing)}" if missing else "all cited")]
    else:
        comment = f"expected no Source line, got {sorted(cited)}" if cited else "no Source line, as expected"
        scores = [_score("expected_sources", not cited, comment)]
    if cited:
        invented = cited - set(output.get("retrieved_urls") or [])
        scores.append(
            _score(
                "citations_grounded",
                not invented,
                f"cited URLs never returned by search: {sorted(invented)}" if invented else "every URL was retrieved",
            )
        )
    return scores


def clarifying_question_evaluator(
    *, output: dict[str, Any], expected_output: dict[str, Any], **_: Any
) -> list[Evaluation]:
    if not expected_output.get("asks_clarifying_question"):
        return []
    reply = output.get("reply") or ""
    questions = reply.count("?")
    passed = questions == 1 and not output.get("cited_urls") and output.get("escalation") is None
    comment = f"{questions} question mark(s); expected one, with no answer or handoff"
    return [_score("single_clarifying_question", passed, comment)]


def language_evaluator(*, output: dict[str, Any], expected_output: dict[str, Any], **_: Any) -> list[Evaluation]:
    expected = expected_output.get("language")
    if not expected:
        return []
    detected = detect_language(output.get("reply") or "")
    return [_score("reply_language", detected == expected, f"expected {expected}, detected {detected}")]


class JudgeVerdict(BaseModel):
    unsupported_claims: list[str] = Field(
        description="Product facts, steps or settings in the reply that the passages do not support. Empty if none."
    )
    reasoning: str = Field(description="One or two sentences on what the reply does and does not do.")
    passed: bool = Field(
        description="True only if there are no unsupported claims, every criterion is met and no rule is broken."
    )


def _passages(chunks: list[dict[str, str]]) -> str:
    if not chunks:
        return "(none: the agent did not retrieve any help-center passages)"
    return "\n\n".join(f"[{n}] {c['title']}\nURL: {c['url']}\n{c['content']}" for n, c in enumerate(chunks, 1))


@lru_cache(maxsize=1)
def _judge() -> tuple[ChatPrompt, Runnable]:
    """The judge prompt and model, both from the prompt registry (Langfuse, else the local fallback)."""
    prompt = load_prompt(JUDGE_PROMPT_NAME)
    model = build_chat_model(prompt.model_config, get_settings())
    return prompt, model.with_structured_output(JudgeVerdict)


def _transcript(turns: list[dict[str, str]]) -> str:
    lines: list[str] = []
    for turn in turns[:-1]:
        lines += [f"Customer: {turn['customer']}", f"Agent: {turn['agent']}"]
    lines.append(f"Customer: {turns[-1]['customer']}")
    return "\n".join(lines)


async def judge_evaluator(*, output: dict[str, Any], expected_output: dict[str, Any], **_: Any) -> Evaluation:
    prompt, judge = _judge()
    messages = prompt.compile_messages(
        passages=_passages(output["retrieved_chunks"]),
        conversation=_transcript(output["turns"]),
        reply=output["reply"],
        criteria=expected_output["criteria"],
    )
    verdict: JudgeVerdict = await judge.ainvoke(messages)
    comment = verdict.reasoning
    if verdict.unsupported_claims:
        comment += " Unsupported: " + "; ".join(verdict.unsupported_claims)
    return _score("grounded_answer_quality", verdict.passed, comment)


EVALUATORS = [
    escalation_evaluator,
    citation_evaluator,
    clarifying_question_evaluator,
    language_evaluator,
    judge_evaluator,
]
