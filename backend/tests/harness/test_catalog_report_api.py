"""`add-harness-task-catalog` tasks 7.1, 7.2 and 8.1: classifier agreement, the labelled-dataset export and the catalog
API (specs `agent-harness-catalog-routing`, `agent-harness-task-catalog`)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.main import create_app
from app.models import AgentSession, AgentTurn, HarnessRun
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.catalog_fixtures import catalog, shipped
from tests.harness.fakes import classifier_transport, make_hosted, settings

ACTOR = {"X-Actor": "alice"}


@pytest.fixture
def client(session_factory):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_classifier_transport=classifier_transport({}))
    with TestClient(app) as c:
        yield c


AZURE = "@azure-openai/gpt-4o-mini"
LOCAL = "@classifier_model/classifier_model"


def _p(method, model=AZURE, step="classify"):
    return {"method": method, "step": step, "model": model}


def _sig(intent, domain, band, *, intent_method="llm_classification", spam=False, conf=0.9):
    d = {"simple": 0.2, "moderate": 0.5, "complex": 0.9}[band]
    intent_prod = _p(intent_method) if intent_method != "llm_estimate" else _p("llm_estimate", "qwen3:8b", "complete")
    return {
        "guards": {"spam": {"triggered": spam, "confidence": None, "producer": _p("llm_classification")}},
        "intent": {"value": intent, "confidence": conf, "producer": intent_prod} if intent else None,
        "domain": {"value": domain, "confidence": conf, "producer": _p("llm_classification")} if domain else None,
        "difficulty": {"value": d, "band": band, "confidence": 0.8, "producer": _p("llm_estimate")},
        "discarded": [], "unmapped": [],
    }


def _shadow_sig(domain, band=None):
    head = {"method": "classifier_head", "step": "classify", "model": LOCAL}
    return {"guards": {"spam": {"triggered": False, "confidence": 0.9, "producer": {**head, "head": "spam"}}},
            "intent": None,
            "domain": {"value": domain, "confidence": 0.8, "producer": {**head, "head": "ag_news"}} if domain else None,
            "difficulty": None if band is None else {"value": 0.2, "band": band, "producer": head},
            "discarded": [], "unmapped": []}


def _run(session, agent, i, *, sig, shadow=None, action="handoff", status="ok", text=None, traffic="live",
         own=None):
    sess = session.scalar(select(AgentSession).where(AgentSession.agent_id == agent.id))
    if sess is None:
        sess = AgentSession(agent_id=agent.id, external_id="s")
        session.add(sess)
        session.flush()
    session.add(AgentTurn(agent_id=agent.id, session_id=sess.id, external_id=f"t{i}", status="ok",
                          input=text if text is not None else f"question {i}"))
    rec = {"signal": sig, "decision": {"action": action}, "catalog": {"name": "tasks", "version": 1},
           "classifier": "@azure-openai/gpt-4o-mini"}
    if shadow is not None:
        rec["shadow"] = {"classifier": "@classifier_model/classifier_model", "signal": shadow}
    if own is not None:  # add-classifier-improvement-loop: the classifier's own answer
        rec["classifier_signal"] = own
    session.add(HarnessRun(id=f"r{i:04d}", agent_id=agent.id, spec_hash="h", traffic=traffic, turn_external_id=f"t{i}",
                           session_external_id="s", status=status, routing_signal=rec))


# ------------------------------------------------------------------ 7.1 agreement
def test_agreement_shows_where_the_local_classifier_is_weak(session, client):
    agent = make_hosted(session, specs.chatbot("llm-router"))
    for i in range(200):
        shadow_domain = "sports" if i < 162 else "world"
        _run(session, agent, i, sig=_sig("qa", "sports", "simple"), shadow=_shadow_sig(shadow_domain))
    _run(session, agent, 999, sig=_sig("qa", "sports", "simple"))  # no shadow: not part of the report
    session.commit()
    r = client.get(f"/api/harness/agents/{agent.id}/routing/agreement", params={"window": "7d"}).json()
    assert r["runs"] == 200 and r["shadow"] == "@classifier_model/classifier_model"
    domain = r["dimensions"]["domain"]
    assert (domain["compared"], domain["agreed"], domain["agreement"]) == (200, 162, 0.81)
    assert domain["confusion"] == {"sports": {"sports": 162, "world": 38}}
    assert domain["methods"] == {"llm_classification": 200} and domain["shadow_methods"] == {"classifier_head": 200}
    intent = r["dimensions"]["intent"]
    assert intent["covered"] is False and intent["not_covered"] == 200 and intent["agreement"] is None
    assert r["dimensions"]["band"]["not_covered"] == 200
    assert r["dimensions"]["guard:spam"]["agreement"] == 1.0


def test_agreement_with_no_shadow_runs_is_empty(session, client):
    agent = make_hosted(session, specs.chatbot("plain-router"))
    assert client.get(f"/api/harness/agents/{agent.id}/routing/agreement").json()["runs"] == 0
    assert client.get(f"/api/harness/agents/{agent.id}/routing/agreement", params={"window": "1y"}).status_code == 422


# ------------------------------------------------------------------ 7.2 export
def test_the_export_can_train_a_new_head(session, client):
    agent = make_hosted(session, specs.chatbot("llm-router"))
    _run(session, agent, 1, sig=_sig("qa", "sports", "simple"), text="Who won the 2022 World Cup?")
    _run(session, agent, 2, sig=_sig("reasoning", "algebra", "complex", intent_method="llm_estimate"), text="Solve 2x+3=11")
    _run(session, agent, 3, sig=_sig(None, None, "simple", spam=True), action="short_circuit", text="WIN $$$")
    _run(session, agent, 4, sig=_sig("chat", None, "simple"), status="denied", text="[input withheld: denied by policy 'pii']")
    _run(session, agent, 5, sig=_sig("chat", None, "simple"), traffic="test", text="test run")
    session.commit()
    r = client.get(f"/api/harness/agents/{agent.id}/routing/export", params={"window": "7d"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    assert 'filename="llm-router-routing-7d.jsonl"' in r.headers["content-disposition"]
    lines = [json.loads(x) for x in r.text.splitlines()]
    assert [line["text"] for line in lines] == ["Who won the 2022 World Cup?", "Solve 2x+3=11"]
    first = lines[0]
    assert (first["intent"], first["domain"], first["band"], first["difficulty"]) == ("qa", "sports", "simple", 0.2)
    assert first["producers"] == {"intent": {"method": "llm_classification", "model": AZURE},
                                  "domain": {"method": "llm_classification", "model": AZURE},
                                  "band": {"method": "llm_estimate", "model": AZURE}}
    assert first["confidences"]["intent"] == 0.9 and first["catalog_version"] == 1 and first["run_id"] == "r0001"
    only = [json.loads(x) for x in client.get(
        f"/api/harness/agents/{agent.id}/routing/export",
        params={"window": "7d", "method": "llm_classification", "model": AZURE}).text.splitlines()]
    assert "intent" not in only[1] and only[1]["domain"] == "algebra"  # the completion call's intent estimate dropped
    assert all("band" not in line for line in only)  # difficulty is an estimate, not a classification
    other = client.get(f"/api/harness/agents/{agent.id}/routing/export",
                       params={"window": "7d", "method": "llm_classification", "model": LOCAL}).text
    assert other == ""  # nothing was labelled by that model
    assert client.get(f"/api/harness/agents/{agent.id}/routing/export", params={"method": "classifier"}).status_code == 422


# ------------------------------------------------------------------ 8.1 catalog API
def test_get_versions_and_save(client):
    cur = client.get("/api/harness/catalog/tasks").json()
    assert cur["version"] == 1 and cur["document"]["name"] == "tasks" and "intents:" in cur["document_yaml"]
    doc = catalog()
    doc["intents"]["reasoning"]["domains"].append("statistics")
    r = client.put("/api/harness/catalog/tasks", json={"catalog": doc}, headers=ACTOR)
    assert r.status_code == 200 and r.json()["created"] and r.json()["version"] == 2
    again = client.put("/api/harness/catalog/tasks", json={"catalog": doc}, headers=ACTOR).json()
    assert again["created"] is False and again["version"] == 2
    assert [v["version"] for v in client.get("/api/harness/catalog/tasks/versions").json()] == [2, 1]
    audit = client.get("/api/harness/audit").json()
    assert audit[0]["action"] == "catalog.update" and audit[0]["actor"] == "alice"


def test_yaml_text_is_accepted(client):
    import yaml

    doc = catalog(description="edited as text")
    r = client.put("/api/harness/catalog/tasks", json={"catalog": yaml.safe_dump(doc)}, headers=ACTOR)
    assert r.status_code == 200 and r.json()["document"]["description"] == "edited as text"


def test_validate_and_save_errors(client, session):
    bad = catalog(difficulty={"bands": [{"id": "a", "from": 0, "to": 0.5}]})
    v = client.post("/api/harness/catalog/tasks/validate", json={"catalog": bad}).json()
    assert v["ok"] is False and v["errors"][0]["path"] == "difficulty.bands"
    r = client.put("/api/harness/catalog/tasks", json={"catalog": bad})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_catalog"
    assert client.get("/api/harness/catalog/nope").status_code == 404
    v = client.post("/api/harness/catalog/other/validate", json={"catalog": shipped()}).json()
    assert v["ok"] is False and v["errors"][0]["rule"] == "name_fixed"


def test_a_stranding_save_is_409_until_accepted(client, session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    make_hosted(session, specs.catalog_router())
    session.commit()
    doc = catalog()
    doc["intents"]["generation"]["target_kind"] = "writer"
    v = client.post("/api/harness/catalog/tasks/validate", json={"catalog": doc}).json()
    assert v["ok"] and v["impact"][0]["agent"] == "catalog-router"
    r = client.put("/api/harness/catalog/tasks", json={"catalog": doc}, headers=ACTOR)
    assert r.status_code == 409 and r.json()["detail"]["impact"][0]["agent"] == "catalog-router"
    r = client.put("/api/harness/catalog/tasks", json={"catalog": doc, "accept_impact": True}, headers=ACTOR)
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["impact"]


# ------------------------------------------------------------------ add-classifier-improvement-loop 1.4
def _own(intent, conf, confident):
    return {"intent": {"value": intent, "confidence": conf, "confident": confident}}


def test_a_deferred_value_is_still_exported_next_to_the_shadows(session, client):
    """The classifier said `qa` at 0.55 and the routing call decided `support`: the line has the used `support`, the
    classifier's own `qa` at 0.55 and the shadow's value."""
    agent = make_hosted(session, specs.chatbot("loop-router"))
    shadow = {**_shadow_sig("product", "simple"),
              "intent": {"value": "support", "confidence": 0.8, "producer": _p("llm_classification", "gemma4:e4b")}}
    _run(session, agent, 1, sig=_sig("support", "product", "simple", intent_method="llm_estimate"), shadow=shadow,
         own=_own("qa", 0.55, False), text="my promo code isnt working")
    session.commit()
    (line,) = [json.loads(x) for x in client.get(f"/api/harness/agents/{agent.id}/routing/export",
                                                 params={"window": "7d"}).text.splitlines()]
    assert line["intent"] == "support"
    assert line["classifier"]["intent"] == {"value": "qa", "confidence": 0.55, "confident": False}
    assert line["shadow"]["intent"] == {"value": "support", "confidence": 0.8}
    assert line["shadow"]["domain"]["value"] == "product" and line["shadow"]["band"]["value"] == "simple"


def test_agreement_is_split_between_confident_and_deferred_turns(session, client):
    agent = make_hosted(session, specs.chatbot("split-router"))
    shadow = {**_shadow_sig(None), "intent": {"value": "support", "confidence": 0.9, "producer": _p("llm_classification")}}
    for i in range(10):  # confident: 8 of 10 agree with the shadow
        _run(session, agent, i, sig=_sig("support" if i < 8 else "chat", None, "simple"), shadow=shadow,
             own=_own("support" if i < 8 else "chat", 0.95, True))
    for i in range(10, 14):  # deferred: 1 of 4 agree
        _run(session, agent, i, sig=_sig("support" if i == 10 else "qa", None, "simple"), shadow=shadow,
             own=_own("qa", 0.5, False))
    _run(session, agent, 99, sig=_sig("support", None, "simple"), shadow=shadow)  # recorded before the change
    session.commit()
    split = client.get(f"/api/harness/agents/{agent.id}/routing/agreement").json()["dimensions"]["intent"]["by_confidence"]
    assert split["confident"] == {"compared": 10, "agreed": 8, "agreement": 0.8}
    assert split["deferred"] == {"compared": 4, "agreed": 1, "agreement": 0.25}
    assert split["unknown"]["compared"] == 1


def test_the_report_says_whether_the_active_revision_runs_a_shadow(session, client):
    """add-classifier-improvement-loop: the page shows agreement only for a router that still runs a shadow."""
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    plain = make_hosted(session, specs.catalog_router("loop-router"))
    shadowed = make_hosted(session, specs.catalog_router("shadow-router", shadow="qwen3:8b"))
    session.commit()
    get = lambda a: client.get(f"/api/harness/agents/{a.id}/routing/agreement").json()  # noqa: E731
    assert get(plain)["shadow_configured"] is False
    assert get(shadowed)["shadow_configured"] is True
