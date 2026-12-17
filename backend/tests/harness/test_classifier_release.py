"""`add-classifier-improvement-loop` group 5: classifier releases - registration, evaluation against the current
classifier, gates, promotion and rollback (spec `classifier-release`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.main import create_app
from app.models import HarnessGoldTurn, HarnessTaskCatalog
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import make_hosted, settings
from tests.harness.test_improvement_loop import _label, _own, _routed

ACTOR = {"X-Actor": "alice"}
CURRENT, CANDIDATE = "http://classifier.local", "http://candidate.local"
LABELS = {"spam": ["ham", "spam"], "intent": ["chat", "classification", "generation", "qa", "reasoning", "support"],
          "label": ["none", "product", "sports", "spam"], "difficulty": ["complex", "moderate", "simple"]}


class Classifiers:
    """Two fake classifier servers. `answers[host](text)` -> intent label (confidence 0.95)."""

    def __init__(self):
        self.answers = {CURRENT: lambda t: "support", CANDIDATE: lambda t: "support"}
        self.labels = {CURRENT: LABELS, CANDIDATE: LABELS}
        self.down: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = f"{request.url.scheme}://{request.url.host}"
        if host in self.down:
            return httpx.Response(503)
        if request.url.path == "/tasks":
            return httpx.Response(200, json={"tasks": [{"task": h, "labels": ls, "version": f"sha256:{host}:{h}"}
                                                       for h, ls in self.labels[host].items()]})
        if request.url.path == "/taxonomy":
            return httpx.Response(200, json={"hash": "sha256:tax"})
        texts = json.loads(request.content).get("texts") or [json.loads(request.content)["text"]]
        results = [{"spam": {"label": "ham", "confidence": 0.99},
                    "intent": {"label": self.answers[host](t), "confidence": 0.95},
                    "label": {"label": "product", "confidence": 0.95},
                    "difficulty": {"label": "simple", "confidence": 0.95}} for t in texts]
        return httpx.Response(200, json={"results": results})


@pytest.fixture
def fakes():
    return Classifiers()


@pytest.fixture
def client(session_factory, fakes):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_classifier_transport=httpx.MockTransport(fakes.handler))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def router(session):
    for name, url in (("classifier_model", CURRENT), ("classifier_candidate", CANDIDATE)):
        repo.create_provider(session, kind="custom", name=name, key_env=None, base_url=url, ack_at=None)
    session.flush()
    agent = make_hosted(session, specs.catalog_router("release-router"))
    session.commit()
    return agent


def _gold(session, router, n, *, intent="support", start=0):
    for i in range(start, start + n):
        _routed(session, router, i, own=_own(intent=("chat", 0.9)), label=_label(intent=intent), text=f"gold {i}")
        session.add(HarnessGoldTurn(agent_id=router.id, run_id=f"r{i:04d}", labels={"intent": intent}, added_by="t"))
    session.commit()


def _register(client, router, **over):
    body = {"candidate_provider": "classifier_candidate",
            "training_cutoff": (datetime.now(UTC) - timedelta(days=1)).isoformat(), **over}
    return client.post(f"/api/harness/agents/{router.id}/releases", json=body, headers=ACTOR)


def _evaluate(client, router, release_id):
    r = client.post(f"/api/harness/agents/{router.id}/releases/{release_id}/evaluate", headers=ACTOR)
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ 5.1 registration
def test_a_candidate_is_registered_with_its_version(client, router):
    r = _register(client, router)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["provider"], body["candidate_provider"], body["endpoint"], body["status"]) == (
        "classifier_model", "classifier_candidate", CANDIDATE, "registered")
    assert body["version"].startswith("sha256:")


def test_registration_refusals(client, router, fakes):
    assert _register(client, router, candidate_provider="nope").json()["detail"]["code"] == "unknown_provider"
    assert _register(client, router, candidate_provider="classifier_model").json()["detail"]["code"] == "same_provider"
    fakes.down.add(CANDIDATE)
    assert _register(client, router).json()["detail"]["code"] == "unreachable"
    fakes.down.clear()
    fakes.labels[CANDIDATE] = {**LABELS, "intent": [*LABELS["intent"], "billing"]}
    detail = _register(client, router).json()["detail"]
    assert detail["code"] == "unmapped_labels" and "head 'intent' can emit 'billing'" in detail["message"]


# ------------------------------------------------------------------ 5.2 / 5.3 evaluation and gates
def test_a_better_candidate_passes_and_gets_recommended_thresholds(client, session, router, fakes):
    _gold(session, router, 30)
    fakes.answers[CURRENT] = lambda t: "chat" if int(t.split()[1]) < 10 else "support"  # 20 of 30 right
    release = _evaluate(client, router, _register(client, router).json()["id"])
    intent = release["evaluation"]["sets"]["fresh_gold"]["intent"]
    assert (intent["candidate"]["accuracy"], intent["current"]["accuracy"]) == (1.0, 0.6667)
    assert release["gates"]["fresh_gold:intent"]["result"] == "met"
    assert release["gates"]["fresh_gold:domain"]["result"] == "insufficient"  # gold has no domain labels
    assert release["status"] == "passed" and release["recommended"]["intent"] == 0.5


def test_a_regression_fails_the_release(client, session, router, fakes):
    _gold(session, router, 100)
    fakes.answers[CURRENT] = lambda t: "chat" if int(t.split()[1]) < 11 else "support"  # 0.89
    fakes.answers[CANDIDATE] = lambda t: "chat" if int(t.split()[1]) < 14 else "support"  # 0.86
    release = _evaluate(client, router, _register(client, router).json()["id"])
    gate = release["gates"]["fresh_gold:intent"]
    assert release["status"] == "failed"
    assert (gate["result"], gate["candidate"], gate["current"]) == ("missed", 0.86, 0.89)


def test_too_little_data_is_insufficient_not_a_pass(client, session, router):
    _gold(session, router, 5)
    assert _evaluate(client, router, _register(client, router).json()["id"])["status"] == "insufficient"


def test_the_cut_off_is_stored_in_utc_and_returned_with_its_offset(client, router):
    """21:40 in India is 16:10 UTC: the cut-off keeps that instant, and the API says it is UTC, so a browser shows it in
    its own zone (a time without an offset would be read as local, and shown 5.5 hours early)."""
    body = _register(client, router, training_cutoff="2026-12-15T21:40:00+05:30").json()
    assert body["training_cutoff"] == "2026-12-15T16:10:00+00:00"
    listed = client.get(f"/api/harness/agents/{router.id}/releases").json()[0]
    assert listed["training_cutoff"] == "2026-12-15T16:10:00+00:00"


def test_rows_from_before_the_training_cut_off_are_excluded(session, router):
    from app.harness.improvement import release as release_mod
    from app.models import HarnessClassifierRelease, HarnessLabelItem

    for i, days_ago in ((1, 5), (2, 1)):  # reviewed 5 days and 1 day ago; the cut-off is 3 days ago
        _routed(session, router, i, own=_own(intent=("chat", 0.97)), label=_label(intent="qa"), text=f"row {i}")
        session.add(HarnessLabelItem(agent_id=router.id, run_id=f"r{i:04d}", dimension="intent", outcome="disagreed",
                                     status="resolved", classifier_value="chat", classifier_confident=True,
                                     labeller_value="qa", final_value="qa", destination="train",
                                     resolved_at=datetime.now(UTC) - timedelta(days=days_ago)))
    rel = HarnessClassifierRelease(agent_id=router.id, provider="classifier_model",
                                   candidate_provider="classifier_candidate", endpoint=CANDIDATE,
                                   training_cutoff=datetime.now(UTC) - timedelta(days=3))
    session.add(rel)
    session.commit()
    rows = release_mod.evaluation_rows(session, rel)
    assert [r["text"] for r in rows["post_cutoff"]] == ["row 2"]


def test_the_frozen_gold_gate_compares_with_the_current_classifiers_report(client, session, router):
    _gold(session, router, 30)

    def report(intent, label):
        return {"backends": {"classifier": {"fields": {"intent": {"macro_f1": intent}, "label": {"macro_f1": label}},
                                            "difficulty": {"exact": 0.7, "within_one": 0.97}}}}

    rid = _register(client, router, frozen_gold=report(0.86, 0.74), baseline_frozen_gold=report(0.854, 0.77)).json()["id"]
    release = _evaluate(client, router, rid)
    assert release["gates"]["frozen_gold:intent"]["result"] == "met"
    assert release["gates"]["frozen_gold:domain"] == {"result": "missed", "candidate": 0.74, "current": 0.77,
                                                      "tolerance": 0.02}
    assert release["status"] == "failed"


def _report(intent, label):
    return {"backends": {"classifier": {"fields": {"intent": {"macro_f1": intent}, "label": {"macro_f1": label}},
                                        "difficulty": {"exact": 0.7, "within_one": 0.97}}}}


def test_reports_attached_after_registration_let_the_release_be_judged_on_frozen_gold_alone(client, router):
    """No fresh gold yet: a frozen-gold evaluation still decides the release, and fresh gold is not part of it."""
    rid = _register(client, router).json()["id"]
    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/evaluate", json={"basis": "frozen_gold"},
                    headers=ACTOR)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_frozen_gold"

    bad = client.put(f"/api/harness/agents/{router.id}/releases/{rid}/frozen-gold",
                     json={"frozen_gold": {"backends": {"llm": {}}}}, headers=ACTOR)
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_report"
    r = client.put(f"/api/harness/agents/{router.id}/releases/{rid}/frozen-gold",
                   json={"frozen_gold": _report(0.86, 0.80), "baseline_frozen_gold": _report(0.85, 0.79)},
                   headers=ACTOR)
    assert r.status_code == 200 and r.json()["has_frozen_gold"] and r.json()["has_frozen_baseline"]

    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/evaluate", json={"basis": "frozen_gold"},
                    headers=ACTOR)
    release = r.json()
    assert set(release["gates"]) == {"frozen_gold:intent", "frozen_gold:domain"}
    assert release["status"] == "passed" and release["basis"] == "frozen_gold"


def test_a_fresh_gold_evaluation_ignores_an_attached_report(client, session, router):
    _gold(session, router, 30)
    rid = _register(client, router, frozen_gold=_report(0.5, 0.5), baseline_frozen_gold=_report(0.9, 0.9)).json()["id"]
    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/evaluate", json={"basis": "fresh_gold"},
                    headers=ACTOR)
    release = r.json()
    assert all(g.startswith("fresh_gold:") for g in release["gates"]) and release["status"] == "passed"
    # both (the default) still lets the frozen-gold regression fail it
    assert _evaluate(client, router, rid)["status"] == "failed"


# ------------------------------------------------------------------ 5.4 promotion and rollback
def _latest_catalog(session):
    session.expire_all()
    row = session.scalar(select(HarnessTaskCatalog).order_by(HarnessTaskCatalog.version.desc()))
    return row, {s["head"]: s.get("min_confidence") for s in row.document["signals"]}


def test_promotion_swaps_the_endpoint_and_the_thresholds_and_rollback_restores_them(client, session, router, fakes):
    _gold(session, router, 30)
    fakes.answers[CURRENT] = lambda t: "chat" if int(t.split()[1]) < 10 else "support"
    rid = _register(client, router).json()["id"]
    _evaluate(client, router, rid)
    _, before = _latest_catalog(session)
    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/promote", json={"thresholds": {"intent": 0.75}},
                    headers=ACTOR)
    assert r.status_code == 200, r.text
    assert r.json()["routers"] == ["release-router"] and r.json()["status"] == "promoted"
    session.expire_all()
    assert repo.get_provider_by_name(session, "classifier_model").base_url == CANDIDATE
    row, after = _latest_catalog(session)
    assert after["intent"] == 0.75 and row.version == r.json()["catalog_version"]
    back = client.post(f"/api/harness/agents/{router.id}/releases/rollback", headers=ACTOR)
    assert back.status_code == 200, back.text
    session.expire_all()
    assert repo.get_provider_by_name(session, "classifier_model").base_url == CURRENT
    assert _latest_catalog(session)[1] == before


def test_only_a_passed_release_is_promoted(client, session, router):
    _gold(session, router, 5)
    rid = _register(client, router).json()["id"]
    _evaluate(client, router, rid)
    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/promote", headers=ACTOR)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_passed"
    assert client.post(f"/api/harness/agents/{router.id}/releases/rollback",
                       headers=ACTOR).json()["detail"]["code"] == "nothing_to_roll_back"


def test_a_failed_catalog_save_leaves_the_provider_unchanged(client, session, router, fakes, monkeypatch):
    from app.harness.catalog.store import CatalogImpact
    from app.harness.improvement import release as release_mod

    _gold(session, router, 30)
    fakes.answers[CURRENT] = lambda t: "chat" if int(t.split()[1]) < 10 else "support"
    rid = _register(client, router).json()["id"]
    _evaluate(client, router, rid)

    def refuse(*a, **k):
        raise CatalogImpact([{"agent": "x", "revision": 1}])

    monkeypatch.setattr(release_mod, "save_catalog", refuse)
    r = client.post(f"/api/harness/agents/{router.id}/releases/{rid}/promote", headers=ACTOR)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "catalog_impact"
    session.expire_all()
    assert repo.get_provider_by_name(session, "classifier_model").base_url == CURRENT
