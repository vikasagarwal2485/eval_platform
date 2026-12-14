"""`add-classifier-improvement-loop` task 9.3: asking the loop's labeller - one of the router's evaluators - through
the gateway, with the catalog's labeller schema, one retry, and no confidence floor (design.md D3)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.scoring.gateway_judge import GatewayJudgeClient
from app.harness.catalog import prompts
from app.harness.catalog.model import TaskCatalog
from app.harness.improvement.label import LabellerUnreachable, gateway_ask, label
from tests.harness.catalog_fixtures import shipped

CAT = TaskCatalog.model_validate(shipped())


def _gateway(*answers, status=200):
    """A gateway that answers each request in turn with `answers` (content strings), recording the bodies."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "nope"}})
        content = answers[min(len(sent), len(answers)) - 1]
        return httpx.Response(200, json={"model": "ollama_chat/gemma4:e4b",
                                         "choices": [{"message": {"role": "assistant", "content": content}}],
                                         "usage": {"prompt_tokens": 400, "completion_tokens": 30}})

    client = GatewayJudgeClient("http://gateway.local", "sk-platform", transport=httpx.MockTransport(handler))
    return gateway_ask(client.bind("eval__gemma4-e4b")), sent


async def test_a_valid_answer_is_read_without_the_confidence_floor():
    answer = {"intent": "qa", "domain": "sports", "difficulty": 0.2,
              "confidence": {"intent": 0.9, "domain": 0.8, "difficulty": 0.3}}
    ask, sent = _gateway(json.dumps(answer))
    got = await label(ask, CAT, "Who won the 2022 World Cup?", "gemma4:e4b")
    assert got.error is None and got.off_catalog == []
    # difficulty at 0.3 confidence is under the catalog's 0.6 floor for routing, but the labeller never routes
    assert got.view == {"intent": {"value": "qa", "confidence": 0.9}, "domain": {"value": "sports", "confidence": 0.8},
                        "band": {"value": "simple", "confidence": 0.3}}
    assert (got.prompt_tokens, got.completion_tokens) == (400, 30) and got.latency_ms is not None
    (body,) = sent
    assert body["model"] == "eval__gemma4-e4b" and body["temperature"] == 0
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema == prompts.labeller_schema(CAT)
    assert schema["properties"]["confidence"]["required"] == ["intent", "domain", "difficulty"]
    assert "guards" not in schema["properties"]
    assert body["messages"][1] == {"role": "user", "content": "Request:\nWho won the 2022 World Cup?"}
    assert "below" not in body["messages"][0]["content"]  # no confidence floor is mentioned to the labeller


async def test_an_invalid_answer_is_asked_again_once():
    good = json.dumps({"intent": "support", "domain": "product", "difficulty": 0.1,
                       "confidence": {"intent": 0.9, "domain": 0.9, "difficulty": 0.9}})
    ask, sent = _gateway("I think this is support.", good)
    got = await label(ask, CAT, "reset my password", "gemma4:e4b")
    assert got.view["intent"]["value"] == "support" and len(sent) == 2
    assert sent[1]["messages"][-1]["content"] == prompts.LABELLER_RETRY_PROMPT
    assert got.prompt_tokens == 800  # both calls are counted


async def test_an_answer_still_invalid_after_the_retry_is_an_error():
    ask, sent = _gateway("no idea", "still no idea")
    got = await label(ask, CAT, "hmm", "gemma4:e4b")
    assert got.view == {} and got.error.startswith("no valid answer") and len(sent) == 2


async def test_a_domain_the_intent_does_not_declare_is_dropped_and_off_catalog_values_are_kept():
    answer = {"intent": "chat", "domain": "sports", "difficulty": 0.9, "confidence": {"intent": 0.7}}
    ask, _ = _gateway(json.dumps(answer))
    got = await label(ask, CAT, "hi there", "gemma4:e4b")
    assert got.view == {"intent": {"value": "chat", "confidence": 0.7}, "band": {"value": "complex", "confidence": None}}
    # an intent the catalog has no place for is kept for the `uncovered` finding; the band is still compared
    ask, _ = _gateway(json.dumps({"intent": "billing", "difficulty": 0.1, "confidence": {}}))
    got = await label(ask, CAT, "refund please", "gemma4:e4b")
    assert got.error is None and got.view == {"band": {"value": "simple", "confidence": None}}
    assert got.off_catalog == [{"dimension": "intent", "value": "billing"}]


@pytest.mark.parametrize("status", [503, 401])
async def test_an_unreachable_or_refusing_gateway_stops_the_pass(status):
    ask, _ = _gateway(status=status)
    with pytest.raises(LabellerUnreachable):
        await label(ask, CAT, "hi", "gemma4:e4b")


async def test_a_rejected_request_is_an_error_for_that_turn():
    ask, _ = _gateway(status=400)
    got = await label(ask, CAT, "hi", "gemma4:e4b")
    assert got.view == {} and "rejected" in got.error
