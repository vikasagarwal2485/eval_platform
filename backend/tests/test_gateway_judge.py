"""route-live-evaluation-through-gateway task 2.1: the live judge's gateway client."""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.scoring.gateway_judge import GatewayJudgeClient
from app.core.scoring.judge import JudgeCall, rubric_schema, run_judge
from app.ollama.client import OllamaUnreachable
from app.providers.errors import ModelBackendError, ProviderError

RUBRIC = [{"name": "Relevance", "description": "on topic"}, {"name": "Tone", "description": "polite"}]
GOOD = {"scores": {"Relevance": {"score": 5, "reason": "yes"}, "Tone": {"score": 3, "reason": "ok"}}}


def gateway(handler):
    seen: list[tuple[dict, dict]] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append((json.loads(request.content), dict(request.headers)))
        return handler(request, len(seen))

    return GatewayJudgeClient("http://gw.local", "sk-eval", transport=httpx.MockTransport(wrapped)), seen


def reply(content, *, status=200, model="ollama_chat/gemma4:e4b"):
    return httpx.Response(status, headers={"x-litellm-model-name": model},
                          json={"model": "eval__x", "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                                "choices": [{"message": {"content": content}}]})


async def test_the_request_and_the_score():
    client, seen = gateway(lambda r, n: reply(json.dumps(GOOD)))
    judge = client.bind("eval__gemma4-e4b-1a2b", turn_id="t-1", session_id="s-1")
    score, metrics = await run_judge(judge, "@ollama-main/gemma4:e4b",
                                     JudgeCall(task="hi", response="hello", rubric=RUBRIC), think=False)
    assert score.outcome == "judged" and score.value == pytest.approx(0.75)
    [(body, headers)] = seen
    assert body["model"] == "eval__gemma4-e4b-1a2b" and body["stream"] is False
    assert (body["temperature"], body["seed"], body["reasoning_effort"]) == (0, 42, "none")
    assert body["response_format"] == {"type": "json_schema",
                                       "json_schema": {"name": "rubric", "schema": rubric_schema(RUBRIC)}}
    assert headers["authorization"] == "Bearer sk-eval"
    assert (headers["x-eval-turn-id"], headers["x-eval-session-id"]) == ("t-1", "s-1")
    [m] = metrics
    assert (m["via"], m["model"], m["prompt_tokens"], m["completion_tokens"]) == (
        "gateway", "ollama_chat/gemma4:e4b", 120, 40)
    assert m["latency_ms"] >= 0 and m["load_duration"] is None


async def test_thinking_left_on_sends_no_reasoning_effort():
    client, seen = gateway(lambda r, n: reply(json.dumps(GOOD)))
    await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC), think=None)
    assert "reasoning_effort" not in seen[0][0]


async def test_json_schema_falls_back_to_json_object_once():
    def handler(request, n):
        if n == 1:
            return httpx.Response(400, json={"error": {"message": "response_format json_schema is not supported"}})
        return reply(json.dumps(GOOD))

    client, seen = gateway(handler)
    score, _ = await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC))
    assert score.outcome == "judged"
    assert [b["response_format"]["type"] for b, _ in seen] == ["json_schema", "json_object"]


@pytest.mark.parametrize("make", [
    lambda r, n: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)),
    lambda r, n: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
    lambda r, n: httpx.Response(503, json={"error": {"message": "down"}}),
])
async def test_an_unreachable_gateway_pauses_rather_than_failing(make):
    client, _ = gateway(make)
    with pytest.raises(OllamaUnreachable):
        await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC))


async def test_a_refusal_is_an_error_judgement_not_retried():
    client, seen = gateway(lambda r, n: httpx.Response(403, json={"error": {"message": "key not allowed on group"}}))
    score, _ = await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC))
    assert score.outcome == "error" and "key not allowed" in score.detail["error"] and len(seen) == 1


async def test_errors_have_the_types_the_worker_expects():
    client, _ = gateway(lambda r, n: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(ProviderError):
        async for _ in client.bind("g").chat_stream(model="m", messages=[]):
            pass
    client, _ = gateway(lambda r, n: httpx.Response(422, json={"error": {"message": "bad body"}}))
    with pytest.raises(ModelBackendError):
        async for _ in client.bind("g").chat_stream(model="m", messages=[]):
            pass


async def test_an_invalid_reply_is_retried_once_like_any_judge():
    client, seen = gateway(lambda r, n: reply("not json" if n == 1 else json.dumps(GOOD)))
    score, metrics = await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC))
    assert score.outcome == "judged" and score.detail["attempts"] == 2 and len(metrics) == 2


async def test_a_refusal_never_carries_a_key_into_the_judgement():
    client = GatewayJudgeClient(
        "http://gw.local", "sk-eval-secret", redact=lambda t: t.replace("prov-secret", "[REDACTED]"),
        transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"error": {
            "message": "bad keys: prov-secret and sk-eval-secret"}})))
    score, _ = await run_judge(client.bind("g"), "m", JudgeCall(task="hi", response="x", rubric=RUBRIC))
    assert score.outcome == "error"
    assert "prov-secret" not in score.detail["error"] and "sk-eval-secret" not in score.detail["error"]
