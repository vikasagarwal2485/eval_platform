"""Suite batches: selected suites replayed through a hosted agent one suite after another, one case at a time
(`app.harness.suite_batch`, `/api/harness/agents/{id}/batches`)."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.harness import suite_batch
from app.main import create_app
from app.models import AgentTurn, HarnessRun, HarnessSuiteBatch
from app.schemas import CaseIn, SuiteIn
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, make_hosted, settings

ACTOR = {"X-Actor": "alice"}


def _reply(body):
    text = body["messages"][-1]["content"]
    if "2+2" in text:
        return Reply("Final answer: 4", model="ollama_chat/qwen3:8b")
    if "sentiment" in text:
        return Reply("negative", model="ollama_chat/qwen3:8b")  # wrong on purpose
    return Reply("A short poem.", model="ollama_chat/qwen3:8b")


@pytest.fixture
def chat():
    return FakeGateway(_reply)


@pytest.fixture
def client(session_factory, chat):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=chat.transport)
    with TestClient(app) as c:
        yield c


def _suite(session_factory, name, cases) -> int:
    with session_factory() as s:
        suite = repo.create_suite(s, SuiteIn(name=name, cases=cases))
        s.commit()
        return suite.id


REASONING = CaseIn(category="reasoning", title="sum", prompt="What is 2+2?", expected="4", comparison="numeric")
SENTIMENT = CaseIn(category="classification", title="mood", prompt="Classify the sentiment: lovely day",
                   labels=["positive", "negative"], expected="positive")
POEM = CaseIn(category="generation", title="poem", prompt="Write a poem.")


def _wait(client, aid, bid, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        out = client.get(f"/api/harness/agents/{aid}/batches/{bid}").json()
        if out["status"] not in ("pending", "running"):
            return out
        time.sleep(0.05)
    raise AssertionError(f"batch {bid} did not finish: {out}")


def test_suites_run_one_after_another_as_live_turns_and_are_scored(client, session, session_factory, chat):
    agent = make_hosted(session, specs.chatbot())
    first = _suite(session_factory, "first", [REASONING, SENTIMENT])
    second = _suite(session_factory, "second", [POEM])
    r = client.post(f"/api/harness/agents/{agent.id}/batches", headers=ACTOR,
                    json={"suite_ids": [second, first]})
    assert r.status_code == 202, r.text
    assert r.json()["total"] == 3
    out = _wait(client, agent.id, r.json()["id"])

    assert out["status"] == "done" and out["completed"] == 3
    # the order the suites were picked in, each suite's cases in their own order
    assert [c["title"] for c in out["cases"]] == ["poem", "sum", "mood"]
    assert [(c["result"], c["status"]) for c in out["cases"]] == [
        ("unscored", "ok"), ("passed", "ok"), ("failed", "ok")]
    by_suite = {s["name"]: s for s in out["suites"]}
    assert by_suite["first"] == {**by_suite["first"], "run": 2, "passed": 1, "failed": 1, "accuracy": 0.5,
                                 "cases": 2}
    assert by_suite["second"]["unscored"] == 1 and by_suite["second"]["accuracy"] is None
    # each case is a recorded live turn, with the case's expected answer as its reference
    with session_factory() as s:
        runs = list(s.scalars(select(HarnessRun).where(HarnessRun.agent_id == agent.id)))
        assert {r.traffic for r in runs} == {"live"} and len(runs) == 3
        turns = {t.id: t for t in s.scalars(select(AgentTurn).where(AgentTurn.agent_id == agent.id))}
    assert all(c["turn_id"] in turns for c in out["cases"])
    assert turns[out["cases"][1]["turn_id"]].reference == "4"
    # the answer-format instruction a model evaluation adds is sent too
    assert "Final answer" in chat.requests[1]["messages"][-1]["content"]


def test_prompts_can_be_sent_as_written(client, session, session_factory, chat):
    agent = make_hosted(session, specs.chatbot())
    sid = _suite(session_factory, "plain", [REASONING])
    r = client.post(f"/api/harness/agents/{agent.id}/batches", headers=ACTOR,
                    json={"suite_ids": [sid], "format_prompts": False})
    _wait(client, agent.id, r.json()["id"])
    assert chat.requests[-1]["messages"][-1]["content"] == "What is 2+2?"


@pytest.mark.parametrize("body,status,code", [
    ({"suite_ids": []}, 422, "no_suites"),
    ({"suite_ids": [999]}, 422, "unknown_suite"),
    ({"suite_ids": ["S", "S"]}, 422, "duplicate_suites"),
    ({"suite_ids": ["S"], "mode": "test"}, 409, "no_staged_revision"),
])
def test_a_batch_that_cannot_start_is_refused(client, session, session_factory, body, status, code):
    agent = make_hosted(session, specs.chatbot())
    sid = _suite(session_factory, "s", [REASONING])
    body = {**body, "suite_ids": [sid if x == "S" else x for x in body["suite_ids"]]}
    r = client.post(f"/api/harness/agents/{agent.id}/batches", headers=ACTOR, json=body)
    assert r.status_code == status, r.text
    assert r.json()["detail"]["code"] == code


def test_one_batch_at_a_time_and_cancel_stops_before_the_next_case(client, session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    sid = _suite(session_factory, "s", [REASONING])
    with session_factory() as s:  # a batch already under way
        s.add(HarnessSuiteBatch(agent_id=agent.id, mode="live", suite_ids=[sid], status="running", total=5))
        s.commit()
        running = s.scalar(select(HarnessSuiteBatch.id))
    r = client.post(f"/api/harness/agents/{agent.id}/batches", headers=ACTOR, json={"suite_ids": [sid]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "batch_running"

    r = client.post(f"/api/harness/agents/{agent.id}/batches/{running}/cancel", headers=ACTOR)
    assert r.status_code == 200 and r.json()["cancel_requested"] is True
    with session_factory() as s:  # the server restarts while it is still marked running
        assert suite_batch.mark_interrupted(s) == 1
        s.commit()
    r = client.post(f"/api/harness/agents/{agent.id}/batches/{running}/cancel", headers=ACTOR)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_running"
    listed = client.get(f"/api/harness/agents/{agent.id}/batches").json()
    assert [b["status"] for b in listed] == ["interrupted"]


async def test_a_cancelled_batch_stops_between_cases(session, session_factory, chat):
    from tests.harness.fakes import runtime

    agent = make_hosted(session, specs.chatbot())
    sid = _suite(session_factory, "s", [REASONING, REASONING, REASONING])
    rt = runtime(session_factory, chat)
    with session_factory() as s:
        suites = suite_batch.plan_batch(s, rt, agent.id, [sid], "live")
        cases = suite_batch.snapshot(suites, True)
        row = HarnessSuiteBatch(agent_id=agent.id, mode="live", suite_ids=[sid], status="pending", total=3,
                                cancel_requested=True)
        s.add(row)
        s.commit()
        bid = row.id
    await suite_batch.run_batch(rt, bid, agent.id, "live", cases)
    with session_factory() as s:
        row = s.get(HarnessSuiteBatch, bid)
        assert row.status == "cancelled" and row.completed == 0
    assert chat.requests == []
