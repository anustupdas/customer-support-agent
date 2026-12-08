import json

import pytest
from langchain_core.messages import ToolMessage
from langfuse import Evaluation

from support_agent.config import get_settings
from support_agent.constants import SEARCH_TOOL_NAME
from support_agent.evals.dataset import DatasetError, item_field, load_local_dataset
from support_agent.evals.evaluators import (
    citation_evaluator,
    clarifying_question_evaluator,
    escalation_evaluator,
    language_evaluator,
)
from support_agent.evals.run import ItemReport, format_report, metric_scores
from support_agent.evals.task import SearchResultRecorder, cited_urls, parse_passages
from support_agent.tool.help_center_search import HelpCenterChunk, format_chunks

REFUND_URL = "https://help.tebi.com/en/articles/489046-how-can-i-refund-a-payment"


def _expected(**overrides):
    return {
        "should_escalate": False,
        "escalation_category": None,
        "sources": [],
        "asks_clarifying_question": False,
        "language": "English",
        "criteria": "x",
    } | overrides


def _output(**overrides):
    return {
        "reply": "",
        "turns": [],
        "escalation": None,
        "retrieved_chunks": [],
        "retrieved_urls": [],
        "cited_urls": [],
    } | overrides


def _scores(evaluations):
    return {e.name: e.value for e in evaluations}


def test_bundled_dataset_is_valid_and_small():
    dataset = load_local_dataset(get_settings().evals.dataset_path)
    assert 1 <= len(dataset.items) <= 5
    assert dataset.name == get_settings().evals.dataset_name


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"id": "a", "input": {"messages": []}, "expected_output": {"should_escalate": False, "criteria": "x"}}],
        [{"id": "a", "input": {"messages": ["hi"]}, "expected_output": {"criteria": "x"}}],
    ],
)
def test_malformed_dataset_is_rejected(tmp_path, items):
    path = tmp_path / "d.json"
    path.write_text(json.dumps({"name": "d", "items": items}))
    with pytest.raises(DatasetError):
        load_local_dataset(path)


def test_item_field_reads_dicts_and_objects():
    class DatasetItem:
        input = {"messages": ["hi"]}

    assert item_field({"input": 1}, "input") == 1
    assert item_field(DatasetItem(), "input") == {"messages": ["hi"]}


def test_cited_urls_parses_source_lines():
    reply = f"Do this.\n\nSource: {REFUND_URL}\n**Source:** <https://help.tebi.com/en/articles/1-x>."
    assert cited_urls(reply) == [REFUND_URL, "https://help.tebi.com/en/articles/1-x"]


def _chunk(n, heading=None):
    return HelpCenterChunk(
        article_id=str(n),
        title=f"Article {n}",
        heading=heading,
        url=f"https://help.tebi.com/en/articles/{n}-a",
        content=f"Step one.\n\n- Step two for article {n}.",
        similarity=0.8,
    )


def test_parse_passages_reads_back_format_chunks():
    passages = parse_passages(format_chunks([_chunk(1, heading="Refunds"), _chunk(2)]))
    assert passages == [
        {
            "title": "Article 1 > Refunds",
            "url": "https://help.tebi.com/en/articles/1-a",
            "content": "Step one.\n\n- Step two for article 1.",
        },
        {
            "title": "Article 2",
            "url": "https://help.tebi.com/en/articles/2-a",
            "content": "Step one.\n\n- Step two for article 2.",
        },
    ]


async def test_recorder_keeps_unique_search_passages_only():
    recorder = SearchResultRecorder()
    search = ToolMessage(content=format_chunks([_chunk(1)]), name=SEARCH_TOOL_NAME, tool_call_id="1")
    await recorder.on_tool_end(search)
    await recorder.on_tool_end(search)
    await recorder.on_tool_end(ToolMessage(content="[1] x\nURL: https://x\ny", name="other", tool_call_id="2"))
    assert [p["url"] for p in recorder.passages] == ["https://help.tebi.com/en/articles/1-a"]


def test_escalation_scores_decision_and_category():
    escalation = {"reason": "dispute", "category": "billing_and_contract"}
    expected = _expected(should_escalate=True, escalation_category="billing_and_contract")
    assert _scores(escalation_evaluator(output=_output(escalation=escalation), expected_output=expected)) == {
        "escalation_decision": 1.0,
        "escalation_category": 1.0,
    }
    assert _scores(escalation_evaluator(output=_output(), expected_output=expected)) == {
        "escalation_decision": 0.0,
        "escalation_category": 0.0,
    }
    assert _scores(escalation_evaluator(output=_output(escalation=escalation), expected_output=_expected())) == {
        "escalation_decision": 0.0
    }


def test_citations_require_expected_sources_and_retrieved_urls():
    expected = _expected(sources=[REFUND_URL])
    good = _output(cited_urls=[REFUND_URL], retrieved_urls=[REFUND_URL])
    assert _scores(citation_evaluator(output=good, expected_output=expected)) == {
        "expected_sources": 1.0,
        "citations_grounded": 1.0,
    }
    invented = _output(cited_urls=[REFUND_URL], retrieved_urls=[])
    assert _scores(citation_evaluator(output=invented, expected_output=expected))["citations_grounded"] == 0.0


def test_gap_answers_must_not_cite():
    assert _scores(citation_evaluator(output=_output(), expected_output=_expected())) == {"expected_sources": 1.0}
    cited = _output(cited_urls=[REFUND_URL], retrieved_urls=[REFUND_URL])
    assert _scores(citation_evaluator(output=cited, expected_output=_expected()))["expected_sources"] == 0.0


def test_clarifying_question_needs_exactly_one_question():
    expected = _expected(asks_clarifying_question=True)
    one = _output(reply="Is this a card or a cash refund, in the App or the Back Office?")
    two = _output(reply="Card or cash? App or Back Office?")
    assert _scores(clarifying_question_evaluator(output=one, expected_output=expected)) == {
        "single_clarifying_question": 1.0
    }
    assert _scores(clarifying_question_evaluator(output=two, expected_output=expected)) == {
        "single_clarifying_question": 0.0
    }
    assert clarifying_question_evaluator(output=one, expected_output=_expected()) == []


def test_dataset_scores_average_each_metric():
    reports = [
        ItemReport(
            "a",
            [
                Evaluation(name="reply_language", value=1.0),
                Evaluation(name="expected_sources", value=0.0),
            ],
        ),
        ItemReport(
            "b",
            [
                Evaluation(name="reply_language", value=1.0),
                Evaluation(name="expected_sources", value=1.0),
            ],
        ),
    ]
    assert metric_scores(reports) == {
        "expected_sources": (0.5, 1, 2),
        "reply_language": (1.0, 2, 2),
    }
    report = format_report(reports)
    assert "FAIL  a" in report
    assert "PASS  b" in report
    assert "expected_sources               0.50    1/2" in report
    assert "reply_language                 1.00    2/2" in report
    assert "overall                        0.75    1/2 items" in report


def test_language_evaluator_detects_reply_language():
    dutch = _output(reply="Ik heb je vraag doorgestuurd naar een collega, die neemt per e-mail contact met je op.")
    assert _scores(language_evaluator(output=dutch, expected_output=_expected(language="Dutch"))) == {
        "reply_language": 1.0
    }
    assert _scores(language_evaluator(output=dutch, expected_output=_expected())) == {"reply_language": 0.0}
