"""Prompts managed in Langfuse, keyed by Langfuse name, with their local fallback data."""

from typing import Any

from support_agent.core.supervisor.constants import PROMPT_NAME
from support_agent.evals.constants import JUDGE_PROMPT_NAME
from support_agent.prompt.fallback_prompts import eval_judge, supervisor

PROMPT_REGISTRY: dict[str, dict[str, Any]] = {
    PROMPT_NAME: supervisor.PROMPT_DATA,
    JUDGE_PROMPT_NAME: eval_judge.PROMPT_DATA,
}
