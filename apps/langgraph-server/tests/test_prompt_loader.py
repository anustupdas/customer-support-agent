from __future__ import annotations

from types import SimpleNamespace

import pytest

from support_agent.core.supervisor.constants import PROMPT_NAME
from support_agent.evals.constants import JUDGE_PROMPT_NAME
from support_agent.prompt import loader
from support_agent.prompt.loader import PromptError, clear_prompt_cache, load_fallback_prompt, load_prompt
from support_agent.prompt.registry import PROMPT_REGISTRY

LANGFUSE_CONFIG = {"model_config": {"model_provider": "openai", "model": "gpt-5.6-sol"}}


class FakeLangfuse:
    def __init__(self, prompt=None, error: Exception | None = None):
        self.prompt, self.error, self.calls = prompt, error, 0

    def get_prompt(self, name, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.prompt


@pytest.fixture(autouse=True)
def _reset_prompt_cache():
    clear_prompt_cache()
    yield
    clear_prompt_cache()


def test_uses_local_fallback_without_langfuse():
    prompt = load_prompt(PROMPT_NAME)
    assert prompt.source == "fallback"
    assert prompt.model_config.model == "gpt-5.6-luna"
    assert "At most 3 `search_help_center` calls" in prompt.compile_system(max_searches_per_turn=3)


@pytest.mark.parametrize("name", sorted(PROMPT_REGISTRY))
def test_every_registered_fallback_is_valid(name):
    assert load_fallback_prompt(name).messages


def test_judge_prompt_fills_system_and_user_messages():
    variables = {"passages": "P", "conversation": "C", "reply": "R", "criteria": "K"}
    messages = load_prompt(JUDGE_PROMPT_NAME).compile_messages(**variables)
    assert [role for role, _ in messages] == ["system", "user"]
    assert all(f"\n{value}\n" in messages[1][1] for value in variables.values())
    assert "{{" not in "".join(content for _, content in messages)


def test_compile_requires_every_variable():
    with pytest.raises(PromptError, match="max_searches_per_turn"):
        load_prompt(PROMPT_NAME).compile_system()


def test_prefers_langfuse_prompt(monkeypatch):
    remote = SimpleNamespace(
        prompt=[{"role": "system", "content": "Remote {{max_searches_per_turn}}"}], config=LANGFUSE_CONFIG, version=4
    )
    monkeypatch.setattr(loader, "get_langfuse", lambda: FakeLangfuse(prompt=remote))

    prompt = load_prompt(PROMPT_NAME)

    assert (prompt.source, prompt.version, prompt.model_config.model) == ("langfuse", 4, "gpt-5.6-sol")
    assert prompt.compile_system(max_searches_per_turn=2) == "Remote 2"


@pytest.mark.parametrize(
    "fake",
    [
        FakeLangfuse(error=ConnectionError("langfuse down")),
        FakeLangfuse(prompt=SimpleNamespace(prompt=[{"role": "system", "content": "x"}], config={}, version=1)),
    ],
    ids=["unreachable", "missing-model-config"],
)
def test_falls_back_when_langfuse_prompt_is_unusable(monkeypatch, fake):
    monkeypatch.setattr(loader, "get_langfuse", lambda: fake)
    assert load_prompt(PROMPT_NAME).source == "fallback"


def test_langfuse_result_is_cached_for_the_ttl(monkeypatch):
    fake = FakeLangfuse(error=ConnectionError("langfuse down"))
    monkeypatch.setattr(loader, "get_langfuse", lambda: fake)

    assert load_prompt(PROMPT_NAME).source == "fallback"
    assert load_prompt(PROMPT_NAME).source == "fallback"

    assert fake.calls == 1


def test_unknown_prompt_is_an_error():
    with pytest.raises(PromptError, match="Unknown prompt"):
        load_prompt("does-not-exist")
