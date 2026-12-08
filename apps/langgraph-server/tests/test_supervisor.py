from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from support_agent.config import Settings, SummarizationSettings
from support_agent.constants import ESCALATE_TOOL_NAME, SEARCH_TOOL_NAME
from support_agent.tool import escalate_to_human, help_center_search
from support_agent.tool.help_center_search import SEARCH_FAILED_MESSAGE, HelpCenterSearchError
from tests.conftest import REFUND_URL, SPLIT_URL, FailingChatModel, stream_turn, tool_call


async def _history(graph, thread_id: str) -> list:
    return (await graph.aget_state({"configurable": {"thread_id": thread_id}})).values["messages"]


async def test_grounded_answer_streams_search_and_reply(make_graph, fake_search):
    reply = f"Open Back Office > Payments > Transactions and select Refund.\nSource: {REFUND_URL}"
    graph, model = make_graph([tool_call(SEARCH_TOOL_NAME, query="refund card payment"), AIMessage(content=reply)])

    events = await stream_turn(graph, thread_id="t1", message="how do I refund a card payment?")

    assert fake_search == ["refund card payment"]
    types = [event["type"] for event in events]
    assert types[:3] == ["HelpCenterSearchStarted", "HelpCenterSearched", "ConversationStarted"]
    assert types[-1] == "ConversationEnded"
    assert "".join(e["content"] for e in events if e["type"] == "ConversationDelta") == reply

    human, ai = await _history(graph, "t1")
    assert isinstance(human, HumanMessage) and human.response_metadata["timestamp"]
    assert ai.content == reply and ai.id == events[2]["id"]
    [searched] = ai.response_metadata["events"]
    assert [s["url"] for s in searched["sources"]] == [REFUND_URL, SPLIT_URL]

    system_prompt = model.calls[0][0]
    assert isinstance(system_prompt, SystemMessage)
    assert "Tebi's customer support agent" in system_prompt.content
    assert "{{" not in system_prompt.content


async def test_follow_up_sees_earlier_turns_without_tool_noise(make_graph):
    graph, model = make_graph([AIMessage(content="Card or cash refund?"), AIMessage(content="For card refunds ...")])

    await stream_turn(graph, thread_id="t2", message="refund not working")
    await stream_turn(graph, thread_id="t2", message="card")

    second_call = [m.content for m in model.calls[1] if isinstance(m, (HumanMessage, AIMessage))]
    assert second_call == ["refund not working", "Card or cash refund?", "card"]
    assert [(m.type, m.content) for m in await _history(graph, "t2")] == [
        ("human", "refund not working"),
        ("ai", "Card or cash refund?"),
        ("human", "card"),
        ("ai", "For card refunds ..."),
    ]


async def test_escalation_carries_redacted_conversation_and_happens_once(make_graph, monkeypatch):
    delivered = []
    monkeypatch.setattr(escalate_to_human, "deliver_escalation", delivered.append)
    escalate_args = {
        "reason": "dispute",
        "category": "billing_and_contract",
        "summary": "Customer wants compensation for Saturday outage",
        "customer_details": "Restaurant De Linde",
    }
    graph, model = make_graph(
        [
            tool_call(ESCALATE_TOOL_NAME, **escalate_args),
            AIMessage(content="A colleague will follow up by email."),
            tool_call(ESCALATE_TOOL_NAME, call_id="call_2", **escalate_args),
            AIMessage(content="A colleague already has this."),
        ]
    )

    first = await stream_turn(graph, thread_id="t3", message="I want compensation. Card 4111 1111 1111 1111")
    second = await stream_turn(graph, thread_id="t3", message="hello??")

    [created] = [e for e in first if e["type"] == "EscalationCreated"]
    assert created["ticket_id"].startswith("ESC-") and created["category"] == "billing_and_contract"
    assert not [e for e in second if e["type"] == "EscalationCreated"]
    assert len(delivered) == 1
    assert delivered[0].conversation == [{"role": "user", "content": "I want compensation. Card [REDACTED_CARD]"}]

    state = (await graph.aget_state({"configurable": {"thread_id": "t3"}})).values
    assert state["escalation"]["ticket_id"] == created["ticket_id"]
    assert state["messages"][1].response_metadata["events"][0]["ticket_id"] == created["ticket_id"]
    retry = [m for m in model.calls[3] if isinstance(m, ToolMessage) and m.tool_call_id == "call_2"]
    assert retry[0].content.startswith(f"Already escalated as {created['ticket_id']}")


async def test_search_failure_tells_model_not_to_guess(make_graph, monkeypatch):
    async def broken(query: str, *, limit: int | None = None):
        raise HelpCenterSearchError("db down")

    monkeypatch.setattr(help_center_search, "asearch_help_center", broken)
    graph, model = make_graph([tool_call(SEARCH_TOOL_NAME, query="split bill"), AIMessage(content="Sorry ...")])

    events = await stream_turn(graph, thread_id="t4", message="how do I split a bill?")

    assert [e["ok"] for e in events if e["type"] == "HelpCenterSearched"] == [False]
    tool_result = [m for m in model.calls[1] if isinstance(m, ToolMessage)][0]
    assert tool_result.content == SEARCH_FAILED_MESSAGE


def _language_policy(call: list) -> str:
    system = call[0].content
    return system.split("## Language Policy\n", 1)[1] if "## Language Policy" in system else ""


async def test_reply_language_is_decided_in_code_for_every_model_call(make_graph, monkeypatch):
    monkeypatch.setattr(escalate_to_human, "deliver_escalation", lambda escalation: None)
    graph, model = make_graph(
        [
            tool_call(ESCALATE_TOOL_NAME, reason="dispute", category="billing_and_contract", summary="Fee dispute"),
            AIMessage(content="A colleague will follow up."),
            AIMessage(content="You're welcome."),
            AIMessage(content="Graag gedaan."),
        ]
    )
    dispute = "I want to dispute the fees on our November invoice. Restaurant: Bistro Noordzee, ledger Noordzee BV."

    await stream_turn(graph, thread_id="t7", message=dispute)
    await stream_turn(graph, thread_id="t7", message="ok")
    await stream_turn(graph, thread_id="t7", message="Kunnen jullie dit snel oplossen alsjeblieft?")

    policies = [_language_policy(call) for call in model.calls]
    assert ["in English" in policy for policy in policies[:3]] == [True, True, True]
    assert "in Dutch" in policies[3]
    state = (await graph.aget_state({"configurable": {"thread_id": "t7"}})).values
    assert state["language"] == "Dutch"


def _settings_with_small_window() -> Settings:
    return Settings(summarization=SummarizationSettings(trigger_messages=4, keep_messages=2))


async def test_long_thread_is_summarized_but_history_is_complete(make_graph):
    graph, model = make_graph(
        [AIMessage(content=f"answer {i}") for i in range(3)], settings=_settings_with_small_window()
    )

    for i in range(3):
        await stream_turn(graph, thread_id="t5", message=f"question {i}")

    last_call = [m.content for m in model.calls[-1]]
    assert any("[COMPRESSED_CONTEXT]" in str(content) for content in last_call)
    assert "question 0" not in last_call
    history = await _history(graph, "t5")
    assert len(history) == 6
    assert history[0].content == "question 0"


@pytest.mark.parametrize("summary_model", [FailingChatModel(responses=[])], ids=["summary-model-down"])
async def test_summary_failure_does_not_fail_the_turn(make_graph, summary_model):
    graph, _ = make_graph(
        [AIMessage(content=f"answer {i}") for i in range(3)],
        summary_model=summary_model,
        settings=_settings_with_small_window(),
    )

    for i in range(3):
        await stream_turn(graph, thread_id="t6", message=f"question {i}")

    assert (await _history(graph, "t6"))[-1].content == "answer 2"
