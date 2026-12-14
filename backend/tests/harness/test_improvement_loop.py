"""`add-classifier-improvement-loop`: labeller reports, enabling a router's loop, the per-turn comparison, the review
queue, exports, the health report and the worker (spec `classifier-improvement-loop`)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from app import repo
from app.main import create_app
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import classifier_transport, make_hosted, settings

ACTOR = {"X-Actor": "alice"}
TAXONOMY = "sha256:a85c90c2146547e32c59b19d891ba1ea17ff85b46c3c914e7f29b3ca01fc0684"


def _backend(intent=0.9215, label=0.8115, exact=0.7882, within=0.9794):
    """A `route_eval` backend entry with the numbers qwen3:8b measured on the 340-row gold set (llms round 3)."""
    return {"fields": {"intent": {"accuracy": 0.92, "macro_f1": intent}, "label": {"accuracy": 0.82, "macro_f1": label},
                       "difficulty": {"accuracy": exact, "macro_f1": 0.77}},
            "difficulty": {"exact": exact, "within_one": within, "mean_abs_score_error": 0.13},
            "gates": {"intent_macro_f1": {"target": 0.5, "value": intent, "met": True}}}  # its own `met` is not trusted


def _report(model="gemma4:e4b", taxonomy=TAXONOMY, **values):
    return {"taxonomy_version": 2, "taxonomy_hash": taxonomy, "gold_rows": 340, "targets": {}, "gated": ["classifier"],
            "backends": {"classifier": _backend(0.854, 0.753, 0.694, 0.968), model: _backend(**values)},
            "passed": False}


@pytest.fixture
def client(session_factory):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_classifier_transport=classifier_transport({}, taxonomy=TAXONOMY))
    with TestClient(app) as c:
        yield c


@pytest.fixture
def router(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()
    agent = make_hosted(session, specs.catalog_router("loop-router"))
    agent.eval_config = {"evaluators": ["gemma4:e4b"]}  # design.md D13: the labeller is one of the router's evaluators
    session.commit()
    return agent


def _upload(client, report, model=None):
    return client.post("/api/harness/improvement/labeller-reports", json={"report": report, "model": model},
                       headers=ACTOR)


# ------------------------------------------------------------------ 2.2 labeller reports
def test_a_report_is_judged_by_the_fixed_gates_not_its_own_flags(client):
    r = _upload(client, _report())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["model"] == "gemma4:e4b" and body["taxonomy_hash"] == TAXONOMY and body["passed"] is True
    assert body["gates"]["intent_macro_f1"] == {"value": 0.9215, "needed": 0.85, "met": True}
    failing = _upload(client, _report(intent=0.79)).json()  # its own gates said met: True
    assert failing["passed"] is False and failing["gates"]["intent_macro_f1"]["met"] is False


def test_a_report_must_name_one_labeller_and_its_taxonomy(client):
    two = _report()
    two["backends"]["qwen3:8b"] = _backend()
    assert _upload(client, two).json()["detail"]["code"] == "no_backend"
    assert _upload(client, two, model="qwen3:8b").json()["model"] == "qwen3:8b"
    no_taxonomy = _report()
    del no_taxonomy["taxonomy_hash"]
    assert _upload(client, no_taxonomy).json()["detail"]["code"] == "invalid_report"


# ------------------------------------------------------------------ 2.3 enabling
def _enable(client, agent, **settings):
    return client.put(f"/api/harness/agents/{agent.id}/improvement", json={"enabled": True, **settings},
                      headers=ACTOR)


def test_a_qualified_labeller_enables_the_loop(client, router):
    _upload(client, _report())
    r = _enable(client, router)
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": True, "labeller": "gemma4:e4b", "schedule_days": 7, "audit_rate": 0.02, "max_classification": "confidential",
                        "updated_by": "alice", "last_report_at": None}
    state = client.get(f"/api/harness/agents/{router.id}/improvement").json()
    assert state["unmet"] == [] and state["labeller"] == "gemma4:e4b" and state["taxonomy_hash"] == TAXONOMY


def test_an_unqualified_labeller_is_refused(client, router):
    _upload(client, _report(intent=0.79))
    r = _enable(client, router)
    assert r.status_code == 422
    (unmet,) = r.json()["detail"]["unmet"]
    assert unmet["condition"] == "labeller_gates" and "intent_macro_f1 0.79 (needs 0.85)" in unmet["message"]


def test_a_report_for_another_taxonomy_does_not_qualify(client, router):
    _upload(client, _report(taxonomy="sha256:old"))
    (unmet,) = _enable(client, router).json()["detail"]["unmet"]
    assert unmet["condition"] == "labeller_report"


def test_a_labeller_that_is_not_one_of_the_routers_evaluators_is_refused(client, router, session):
    _upload(client, _report())
    agent = repo.get_agent(session, router.id)
    agent.eval_config = {"evaluators": ["qwen2.5:7b"]}
    session.commit()
    (unmet,) = _enable(client, router, labeller="gemma4:e4b").json()["detail"]["unmet"]
    assert unmet["condition"] == "labeller_not_evaluator" and "qwen2.5:7b" in unmet["message"]
    (unmet,) = _enable(client, router).json()["detail"]["unmet"]  # the only evaluator has no report
    assert unmet["condition"] == "labeller_report" and unmet["model"] == "qwen2.5:7b"


def test_the_first_qualified_evaluator_is_the_default_labeller(client, router, session):
    _upload(client, _report())
    agent = repo.get_agent(session, router.id)
    agent.eval_config = {"evaluators": ["qwen2.5:7b", "gemma4:e4b"]}
    session.commit()
    assert _enable(client, router).json()["labeller"] == "gemma4:e4b"


def test_a_router_without_an_evaluator_or_custom_classifier_is_refused(client, session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()
    plain = make_hosted(session, specs.catalog_router("plain-router", classifier="qwen3:8b"))
    session.commit()
    _upload(client, _report())
    conditions = {u["condition"] for u in _enable(client, plain).json()["detail"]["unmet"]}
    assert conditions == {"custom_classifier", "evaluator"}


def test_invalid_settings_are_refused_and_disabling_keeps_the_config(client, router):
    _upload(client, _report())
    bad = _enable(client, router, audit_rate=1.5, max_classification="secret").json()["detail"]["unmet"]
    assert {u["condition"] for u in bad} == {"audit_rate", "max_classification"}
    _enable(client, router, audit_rate=0.1)
    off = client.put(f"/api/harness/agents/{router.id}/improvement", json={"enabled": False}, headers=ACTOR).json()
    assert off["enabled"] is False and off["audit_rate"] == 0.1


def test_enabling_is_audited(client, router, session):
    from sqlalchemy import select

    from app.models import HarnessAuditEvent

    _upload(client, _report())
    _enable(client, router)
    actions = [e.action for e in session.scalars(select(HarnessAuditEvent).order_by(HarnessAuditEvent.id))
               if e.action.startswith("improvement.")]
    assert actions == ["improvement.labeller_report", "improvement.enable"]



# ------------------------------------------------------------------ 3.1 comparison
def _own(**dims):
    return {d: {"value": v, "confidence": c, "confident": c >= 0.8} for d, (v, c) in dims.items()}


# design.md D3: the labeller is asked by the worker, by the turn's recorded text. The fake answers what each test
# registered for that text, and records every text it was sent.
_LABELS: dict = {}
_ASKED: list[str] = []


@pytest.fixture(autouse=True)
def _fresh_labels():
    _LABELS.clear()
    _ASKED.clear()


def _label(intent=None, domain=None, band=None, *, failed=False, off=None):
    from app.harness.improvement.label import Label

    if failed:
        return Label(error="no valid answer after a retry")
    view = {k: {"value": v, "confidence": c} for k, v, c in (("intent", intent, 0.9), ("domain", domain, 0.8),
                                                            ("band", band, 0.9)) if v}
    return Label(view=view, off_catalog=off or [], latency_ms=9000.0)


def _labeller(allowed=lambda level: True, unreachable_on=None):
    from app.harness.improvement import compare
    from app.harness.improvement.label import LabellerUnreachable

    async def ask(text):
        if unreachable_on is not None and text == unreachable_on:
            raise LabellerUnreachable("the gateway could not be reached")
        _ASKED.append(text)
        return _LABELS[text]

    return compare.Labeller(model="gemma4:e4b", allowed=allowed, label=ask)


def _collect(session, cfg, labeller="default"):
    from app.harness.improvement import compare

    return asyncio.run(compare.collect(session, cfg, _labeller() if labeller == "default" else labeller))


def _routed(session, agent, i, *, own, label, action="handoff", status="ok", text=None, level="internal",
            keep_own=True, started=None):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select

    from app.models import AgentSession, AgentTurn, HarnessRun

    sess = session.scalar(select(AgentSession).where(AgentSession.agent_id == agent.id))
    if sess is None:
        sess = AgentSession(agent_id=agent.id, external_id="s")
        session.add(sess)
        session.flush()
    text = text if text is not None else f"request {i}"
    session.add(AgentTurn(agent_id=agent.id, session_id=sess.id, external_id=f"t{i}", status="ok", input=text))
    if label is not None:
        _LABELS[text] = label
    rec = {"signal": {}, "decision": {"action": action}, "catalog": {"name": "tasks", "version": 5}}
    if keep_own:
        rec["classifier_signal"] = own
    started = started or datetime.now(UTC) - timedelta(days=2) + timedelta(minutes=i)  # inside a report's window
    session.add(HarnessRun(id=f"r{i:04d}", agent_id=agent.id, spec_hash="h", traffic="live", turn_external_id=f"t{i}",
                           session_external_id="s", status=status, routing_signal=rec, data_classification=level,
                           started_at=started))
    session.flush()


def _cfg(session, agent, **over):
    from app.models import HarnessImprovementConfig

    cfg = HarnessImprovementConfig(**{"agent_id": agent.id, "enabled": True, "schedule_days": 7, "audit_rate": 0.0,
                                      "max_classification": "confidential", "updated_by": "t", **over})
    session.add(cfg)
    session.flush()
    return cfg


def _items(session, agent):
    from sqlalchemy import select

    from app.models import HarnessLabelItem

    return {(i.run_id, i.dimension): i for i in session.scalars(
        select(HarnessLabelItem).where(HarnessLabelItem.agent_id == agent.id))}


def test_agreement_where_the_classifier_was_unsure_is_a_training_row(session, router):

    _routed(session, router, 1, own=_own(intent=("support", 0.62)), label=_label(intent="support"))
    out = _collect(session, _cfg(session, router))
    assert out.skipped == {} and out.runs == 1 and out.items, out
    item = _items(session, router)[("r0001", "intent")]
    assert (item.outcome, item.status, item.final_value, item.destination) == ("agreed_unsure", "auto", "support", "train")


def test_a_confident_disagreement_goes_to_review(session, router):

    _routed(session, router, 1, own=_own(intent=("chat", 0.97), domain=("product", 0.9)),
            label=_label(intent="support", domain="product"))
    _collect(session, _cfg(session, router))
    items = _items(session, router)
    intent = items[("r0001", "intent")]
    assert (intent.outcome, intent.status, intent.queue_reason) == ("disagreed", "open", "disagreed")
    assert (intent.classifier_value, intent.classifier_confidence, intent.labeller_value) == ("chat", 0.97, "support")
    assert items[("r0001", "domain")].status == "none"  # agreed confidently, not audited at rate 0


def test_turns_that_must_not_be_used_are_skipped(session, router):

    both = {"own": _own(intent=("chat", 0.9)), "label": _label(intent="support")}
    _routed(session, router, 1, **both, action="short_circuit")
    _routed(session, router, 2, **both, status="denied")
    _routed(session, router, 3, **both, text="[input withheld: denied by policy 'pii']")
    _routed(session, router, 4, own=_own(intent=("chat", 0.9)), label=_label(failed=True))
    _routed(session, router, 5, **both, level="restricted")
    _routed(session, router, 6, **both, keep_own=False)
    _routed(session, router, 7, **both, level="confidential")  # within the limit, but not on the labeller's provider
    out = _collect(session, _cfg(session, router), _labeller(allowed=lambda level: level != "confidential"))
    assert out.runs == 7 and _items(session, router) == {}
    assert out.skipped == {"guarded": 1, "denied": 1, "input_withheld": 1, "label_failed": 1,
                           "classification_above_limit": 1, "no_classifier_signal": 1, "labeller_not_allowed": 1}
    assert _ASKED == ["request 4"]  # only the run that passed every rule was ever sent to the labeller


def test_without_a_labeller_runs_are_skipped_not_labelled(session, router):
    """design.md D13: the loop's labeller was removed from the router's evaluators."""
    _routed(session, router, 1, own=_own(intent=("chat", 0.9)), label=_label(intent="support"))
    out = _collect(session, _cfg(session, router), None)
    assert out.skipped == {"labeller_not_configured": 1} and _ASKED == [] and _items(session, router) == {}


def test_each_run_is_compared_once_and_the_watermark_moves(session, router):

    _routed(session, router, 1, own=_own(intent=("chat", 0.9)), label=_label(intent="support"))
    cfg = _cfg(session, router)
    assert _collect(session, cfg).runs == 1 and cfg.watermark_run_id == "r0001"
    assert _collect(session, cfg).runs == 0  # nothing after the watermark
    cfg.watermark_at = cfg.watermark_run_id = None  # even re-reading the run never duplicates it
    assert _collect(session, cfg).skipped == {"already_compared": 1} and len(_items(session, router)) == 1
    assert _ASKED == ["request 1"]  # and never asks the labeller again
    from app.models import HarnessRunLabel

    stored = session.get(HarnessRunLabel, "r0001")
    assert stored.model == "gemma4:e4b" and stored.label["intent"]["value"] == "support" and stored.error is None


def test_an_unreachable_labeller_delays_labels_without_losing_turns(session, router):
    """design.md D3: an outage stops the pass at the turn it could not label; nothing after it is compared, and the
    watermark stays put, so the turn is labelled on a later tick."""
    _routed(session, router, 1, own=_own(intent=("chat", 0.9)), label=_label(intent="support"))
    _routed(session, router, 2, own=_own(intent=("chat", 0.9)), label=_label(intent="support"))
    _routed(session, router, 3, own=_own(intent=("chat", 0.9)), label=_label(intent="chat"))
    cfg = _cfg(session, router)
    out = _collect(session, cfg, _labeller(unreachable_on="request 2"))
    assert out.stopped and out.runs == 1 and cfg.watermark_run_id == "r0001" and _ASKED == ["request 1"]
    out = _collect(session, cfg)  # the gateway is back
    assert out.runs == 2 and out.stopped is None and cfg.watermark_run_id == "r0003"
    assert {k[0] for k in _items(session, router)} == {"r0001", "r0002", "r0003"}


def test_a_running_run_holds_the_watermark_even_when_a_later_run_finished_first(session, router):
    """Found in the live check: a long hand-off was still running when a tick compared the runs around it. Moving the
    watermark past it would mean it is never compared."""
    from datetime import UTC, datetime, timedelta

    from app.harness.improvement import compare
    from app.models import HarnessRun

    _routed(session, router, 1, own=_own(intent=("reasoning", 1.0)), label=_label(intent="qa"), status="running")
    _routed(session, router, 2, own=_own(intent=("chat", 0.9)), label=_label(intent="chat"))
    run = session.get(HarnessRun, "r0001")
    run.routing_signal, run.started_at = None, datetime.now(UTC)  # a running run has no routing record yet
    session.get(HarnessRun, "r0002").started_at = datetime.now(UTC) + timedelta(seconds=1)
    session.flush()
    cfg = _cfg(session, router)
    assert _collect(session, cfg).runs == 0 and cfg.watermark_run_id is None

    run.status = "ok"
    run.routing_signal = {"signal": {}, "decision": {"action": "handoff"}, "catalog": {"version": 5},
                          "classifier_signal": _own(intent=("reasoning", 1.0))}
    session.flush()
    assert _collect(session, cfg).runs == 2 and cfg.watermark_run_id == "r0002"
    assert _items(session, router)[("r0001", "intent")].outcome == "disagreed"

    _routed(session, router, 3, own={}, label=None, status="running")  # stuck: the backend stopped mid-turn
    stuck = session.get(HarnessRun, "r0003")
    stuck.routing_signal, stuck.started_at = None, datetime.now(UTC) - compare.RUNNING_GRACE - timedelta(minutes=1)
    cfg.watermark_at = datetime.now(UTC) - compare.RUNNING_GRACE - timedelta(minutes=2)
    cfg.watermark_run_id = None
    session.flush()
    out = _collect(session, cfg)
    assert out.skipped.get("never_finished") == 1 and out.skipped.get("already_compared") == 2


def test_the_audit_sample_is_deterministic_and_close_to_its_rate():
    from app.harness.improvement import compare

    picks = [compare.audited(f"r{i}", "intent", 0.02) for i in range(5000)]
    assert picks == [compare.audited(f"r{i}", "intent", 0.02) for i in range(5000)]
    assert 0.01 < sum(picks) / len(picks) < 0.03
    assert not any(compare.audited(f"r{i}", "intent", 0.0) for i in range(100))


# ------------------------------------------------------------------ 3.3 review queue / 3.4 exports
def _collected(session, router, audit_rate=0.0):

    cfg = _cfg(session, router, audit_rate=audit_rate)
    while _collect(session, cfg).runs:  # design.md D4: at most 50 runs a tick
        pass
    session.commit()


def _resolve(client, router, item_id, **body):
    return client.post(f"/api/harness/agents/{router.id}/improvement/queue/{item_id}", json=body, headers=ACTOR)


def test_the_queue_puts_confident_disagreements_first(client, session, router):
    _routed(session, router, 1, own=_own(intent=("qa", 0.55)), label=_label(intent="support"))
    _routed(session, router, 2, own=_own(intent=("chat", 0.97)), label=_label(intent="support"))
    _routed(session, router, 3, own=_own(intent=("chat", 0.88)), label=_label(intent="support"))
    _collected(session, router)
    queue = client.get(f"/api/harness/agents/{router.id}/improvement/queue").json()
    assert [q["run_id"] for q in queue] == ["r0002", "r0003", "r0001"]
    assert queue[0]["text"] == "request 2" and queue[0]["labeller"]["value"] == "support"


def test_a_reviewer_corrects_a_disagreement_into_training_data(client, session, router):
    _routed(session, router, 1, own=_own(intent=("chat", 0.97)), label=_label(intent="qa"),
            text="my promo code isnt working")
    _collected(session, router)
    (item,) = client.get(f"/api/harness/agents/{router.id}/improvement/queue").json()
    r = _resolve(client, router, item["id"], action="choose", value="support", destination="train")
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["final_value"], r.json()["resolved_by"]) == ("resolved", "support", "alice")
    assert _resolve(client, router, item["id"], action="discard").json()["detail"]["code"] == "not_open"
    export = client.get(f"/api/harness/agents/{router.id}/improvement/export").json()
    assert export["train"]["csv"] == ("text,intent,label,difficulty,source\n"
                                      "my promo code isnt working,support,,,platform:reviewed\n")
    assert export["train"]["by_origin"] == {"reviewed": 1} and export["taxonomy_hash"] == TAXONOMY


def test_a_turn_goes_to_gold_and_never_to_training(client, session, router):
    _routed(session, router, 1, own=_own(intent=("chat", 0.97), band=("simple", 0.6)),
            label=_label(intent="support", band="simple"), text="refund for a duplicate charge")
    _collected(session, router)  # band: agreed while unsure -> an automatic training row for the same turn
    (item,) = client.get(f"/api/harness/agents/{router.id}/improvement/queue").json()
    assert _resolve(client, router, item["id"], action="accept_labeller", destination="gold").status_code == 200
    export = client.get(f"/api/harness/agents/{router.id}/improvement/export").json()
    assert export["train"]["rows"] == 0 and export["excluded"] == {"in_gold": 1}
    assert export["gold"]["csv"].splitlines()[1] == "refund for a duplicate charge,support,,,platform:gold"


def test_invalid_resolutions_are_refused(client, session, router):
    _routed(session, router, 1, own=_own(intent=("chat", 0.97)), label=_label(intent="qa"))
    _routed(session, router, 2, own=_own(intent=("chat", 0.97)), label=_label(intent="qa"))
    _collected(session, router)
    first, second = client.get(f"/api/harness/agents/{router.id}/improvement/queue").json()
    assert _resolve(client, router, first["id"], action="choose", value="billing",
                    destination="train").json()["detail"]["code"] == "unknown_value"
    assert _resolve(client, router, first["id"], action="accept_labeller").json()["detail"]["code"] == "invalid_destination"
    assert _resolve(client, router, first["id"], action="discard").json()["status"] == "discarded"
    assert _resolve(client, router, 999, action="discard").status_code == 404
    assert _resolve(client, router, second["id"], action="accept_labeller", destination="train").status_code == 200


def test_no_text_is_in_both_files(client, session, router):
    for i, text in ((1, "same words"), (2, "same words"), (3, "other words")):
        _routed(session, router, i, own=_own(intent=("chat", 0.97)), label=_label(intent="qa"), text=text)
    _routed(session, router, 4, own=_own(intent=("qa", 0.5)), label=_label(intent="qa"), text="unsure but agreed")
    _collected(session, router)
    items = client.get(f"/api/harness/agents/{router.id}/improvement/queue").json()
    by_run = {i["run_id"]: i["id"] for i in items}
    _resolve(client, router, by_run["r0001"], action="accept_labeller", destination="gold")
    _resolve(client, router, by_run["r0002"], action="accept_labeller", destination="train")
    _resolve(client, router, by_run["r0003"], action="accept_classifier", destination="train")
    export = client.get(f"/api/harness/agents/{router.id}/improvement/export").json()
    train = {line.split(",")[0] for line in export["train"]["csv"].splitlines()[1:]}
    gold = {line.split(",")[0] for line in export["gold"]["csv"].splitlines()[1:]}
    assert gold == {"same words"} and train == {"other words", "unsure but agreed"} and not train & gold
    assert export["train"]["by_origin"] == {"reviewed": 1, "agreed": 1} and export["excluded"] == {"text_in_gold": 1}
    assert export["catalog"]["name"] == "tasks"


# ------------------------------------------------------------------ 4.1 / 4.2 health report
def _report_now(client, router):
    r = client.post(f"/api/harness/agents/{router.id}/improvement/reports", headers=ACTOR)
    assert r.status_code == 201, r.text
    return r.json()


def test_a_weak_cell_is_named(client, session, router):
    """Over the window the classifier and labeller agree on 12 of 30 turns the labeller placed in support/product."""
    for i in range(30):
        _routed(session, router, i, own=_own(intent=("support" if i < 12 else "chat", 0.9), domain=("product", 0.9)),
                label=_label(intent="support", domain="product"))
    for i in range(30, 52):  # a healthy cell: never a finding
        _routed(session, router, i, own=_own(intent=("qa", 0.95)), label=_label(intent="qa", domain="sports"))
    _collected(session, router)
    report = _report_now(client, router)
    low = [f for f in report["findings"] if f["type"] == "low_agreement"]
    assert low == [{"type": "low_agreement", "dimension": "intent",
                    "cells": [{"intent": "support", "label": "product", "level": None}], "agreed": 12, "compared": 30,
                    "message": "intent: 12 of 30 turns the labeller placed in support/product agree"}]
    body = report["body"]
    assert body["runs"] == 52 and body["decided_share"]["intent"] == {"turns": 52, "decided": 52, "share": 1.0}
    assert body["agreement"]["intent"]["confident"] == {"compared": 52, "agreed": 34, "agreement": 0.6538}
    assert body["agreement"]["intent"]["confusion"]["chat"] == {"support": 18}
    assert body["suggested_build"] == "--extra-batches product=2"


def test_calibration_and_uncovered_findings(client, session, router):
    from app.harness.catalog.store import current
    from app.harness.improvement import review

    for i in range(12):  # confident (0.95) but reviewers say wrong 10 of 12 times
        _routed(session, router, i, own=_own(intent=("chat", 0.95)), label=_label(intent="support"))
    for i in range(12, 18):
        _routed(session, router, i, own=_own(intent=("qa", 0.95)),
                label=_label(intent="qa", off=[{"dimension": "intent", "value": "billing"}]))
    _collected(session, router)
    cat, _ = current(session, "tasks")
    for n, item in enumerate(review.queue(session, router.id)):
        review.resolve(session, item, cat, action="accept_classifier" if n < 2 else "accept_labeller",
                       destination="train", value=None, actor="alice")
    session.commit()
    types = {f["type"]: f for f in _report_now(client, router)["findings"]}
    assert types["calibration_gap"]["band"] == [0.9, 1.0] and types["calibration_gap"]["accuracy"] == 0.1667
    assert types["uncovered"]["count"] == 6 and types["uncovered"]["values"][0]["value"] == "billing"


def test_a_recall_drop_is_found_against_the_previous_report(client, session, router):
    from app.harness.catalog.store import current
    from app.harness.improvement import health, review
    from app.models import HarnessClassifierReport

    cat, _ = current(session, "tasks")
    cfg = _cfg(session, router)
    session.add(HarnessClassifierReport(agent_id=router.id, window_end=__import__("datetime").datetime(2026, 11, 1),
                                        trigger="schedule", findings=[], created_by="t",
                                        body={"recall": {"intent": {"support": {"reviewed": 20, "recall": 0.9}}}}))
    for i in range(10):
        _routed(session, router, i, own=_own(intent=("chat" if i < 4 else "support", 0.95)),
                label=_label(intent="qa"))

    _collect(session, cfg)
    for item in review.queue(session, router.id):  # reviewers say every one was `support`: 6 of 10 recalled
        review.resolve(session, item, cat, action="choose", value="support", destination="train", actor="a")
    row = health.produce(session, cfg, cat, trigger="manual", actor="a")
    (drop,) = [f for f in row.findings if f["type"] == "recall_drop"]
    assert (drop["before"], drop["now"], drop["cells"][0]["intent"]) == (0.9, 0.6, "support")


def test_reports_are_kept_and_the_loop_must_exist(client, session, router):
    assert client.post(f"/api/harness/agents/{router.id}/improvement/reports",
                       headers=ACTOR).json()["detail"]["code"] == "loop_not_configured"
    _cfg(session, router)
    session.commit()
    _report_now(client, router)
    _report_now(client, router)
    assert len(client.get(f"/api/harness/agents/{router.id}/improvement/reports").json()) == 2


# ------------------------------------------------------------------ 3.2 worker
def test_the_worker_compares_each_run_once_and_reports_when_due(session, session_factory, router):
    from datetime import UTC, datetime, timedelta

    from app.harness.improvement.worker import ImprovementWorker
    from app.models import HarnessClassifierReport

    cfg = _cfg(session, router)
    _routed(session, router, 1, own=_own(intent=("chat", 0.97)), label=_label(intent="support"))
    session.commit()
    now = [datetime.now(UTC)]
    async def factory(session, agent, cfg, cat):
        async def close():
            closed.append(agent.id)

        return _labeller(), close

    closed: list[int] = []
    worker = ImprovementWorker(session_factory, clock=lambda: now[0], labeller_factory=factory)
    first = asyncio.run(worker.tick())
    assert (first.routers, first.runs, first.labelled, first.reports, first.errors) == (1, 1, 1, 1, {})
    second = asyncio.run(worker.tick())
    assert (second.runs, second.reports) == (0, 0)  # nothing new, next report not due for a week
    now[0] += timedelta(days=7)
    assert asyncio.run(worker.tick()).reports == 1 and closed == [router.id] * 3
    reports = list(session.scalars(__import__("sqlalchemy").select(HarnessClassifierReport)))
    assert [r.trigger for r in reports] == ["schedule", "schedule"]
    assert len(_items(session, router)) == 1
    cfg.enabled = False
    session.commit()
    assert asyncio.run(worker.tick()).routers == 0  # a disabled router is skipped


# ------------------------------------------------------------------ a turn's page: the routing decision, checked
def _turn(session, agent, i):
    from sqlalchemy import select

    from app.models import AgentTurn

    return session.scalar(select(AgentTurn).where(AgentTurn.agent_id == agent.id, AgentTurn.external_id == f"t{i}"))


def test_a_turns_page_shows_its_routing_decision_as_the_labeller_checked_it(client, session, router):
    _routed(session, router, 1, own=_own(intent=("reasoning", 0.99), band=("moderate", 0.56)),
            label=_label(intent="reasoning", band="simple"))
    cfg = _cfg(session, router)
    session.commit()
    turn = _turn(session, router, 1)
    pending = client.get(f"/api/agents/{router.id}/turns/{turn.id}").json()["routing_check"]
    assert pending == {"state": "pending", "labeller": None}

    _collect(session, cfg)
    session.commit()
    check = client.get(f"/api/agents/{router.id}/turns/{turn.id}").json()["routing_check"]
    assert (check["state"], check["labeller"], check["error"]) == ("checked", "gemma4:e4b", None)
    dims = {d["dimension"]: d for d in check["dimensions"]}
    assert set(dims) == {"intent", "band"}  # the domain: neither side gave one
    assert (dims["intent"]["outcome"], dims["intent"]["labeller_value"]) == ("agreed_confident", "reasoning")
    assert (dims["band"]["outcome"], dims["band"]["status"], dims["band"]["classifier_confidence"],
            dims["band"]["labeller_value"]) == ("disagreed", "open", 0.56, "simple")


def test_a_turn_not_checked_says_why(session, router):
    from app.harness.improvement.turn_view import routing_check

    _routed(session, router, 1, own=_own(intent=("chat", 0.9)), label=None)
    assert routing_check(session, _turn(session, router, 1)) == {"state": "off"}
    cfg = _cfg(session, router)
    _routed(session, router, 2, own={}, label=None, action="short_circuit")
    _routed(session, router, 3, own={}, label=None, level="restricted")
    assert routing_check(session, _turn(session, router, 2)) == {"state": "skipped", "reason": "guarded"}
    assert routing_check(session, _turn(session, router, 3)) == {"state": "skipped",
                                                                 "reason": "classification_above_limit"}
    _collect(session, cfg, labeller=None)  # the loop passes turn 1 without a labeller: never labelled
    assert routing_check(session, _turn(session, router, 1)) == {"state": "skipped", "reason": "not_labelled"}


def test_an_unscored_answer_names_the_model_and_step_that_wrote_it(session, router):
    """The router's only evaluator solved part of the answer in its hand-off target: the page says so, instead of a
    bare 'every evaluator produced (part of) this turn'."""
    from app.harness.improvement.turn_view import evaluator_exclusions
    from app.models import Agent, HarnessRun

    repo.create_provider(session, kind="ollama", name="ollama-main", key_env=None, base_url=None, ack_at=None)
    _routed(session, router, 1, own=_own(intent=("reasoning", 0.99)), label=None)
    target = session.query(Agent).filter(Agent.id != router.id).first() or router
    session.get(HarnessRun, "r0001").spans = [{"type": "llm", "kind": "routing", "model": "ollama_chat/qwen3:8b"}]
    session.add(HarnessRun(id="child", agent_id=target.id, spec_hash="h", traffic="live", turn_external_id="c1",
                           session_external_id="s", status="ok", parent_run_id="r0001", depth=1, spans=[
                               {"type": "llm", "kind": "plan", "model": "ollama_chat/qwen3:8b"},
                               {"type": "llm", "kind": "solve", "model": "ollama_chat/gemma4:e4b"}]))
    turn = _turn(session, router, 1)
    turn.models = ["ollama_chat/qwen3:8b", "ollama_chat/gemma4:e4b"]
    session.flush()
    assert evaluator_exclusions(session, turn, ["@ollama-main/gemma4:e4b", "llama3.1:8b"]) == [{
        "evaluator": "@ollama-main/gemma4:e4b", "model": "ollama_chat/gemma4:e4b",
        "steps": [{"agent": target.name, "step": "solve"}]}]


def test_the_turn_list_says_which_routed_turns_had_their_routing_checked(client, session, router):
    _routed(session, router, 1, own=_own(intent=("chat", 0.97)), label=_label(intent="support"))
    _routed(session, router, 2, own=_own(intent=("chat", 0.97)), label=_label(failed=True))
    _routed(session, router, 3, own=_own(intent=("chat", 0.97)), label=None, status="running")
    _collect(session, _cfg(session, router))
    session.commit()
    rows = {t["external_id"]: t["routing"] for t in client.get(f"/api/agents/{router.id}/turns").json()}
    assert rows == {"t1": {"checked": True, "disagreed": 1},  # its intent disagreement is waiting for review
                    "t2": {"checked": False, "disagreed": 0},  # the labeller gave no valid answer
                    "t3": {"checked": False, "disagreed": 0}}  # still running, so not compared yet


def test_an_on_demand_report_covers_the_last_schedule_length_not_the_time_since_the_last_report(session, router):
    """Right after a scheduled report, `Report now` still covers the past week - it neither comes out empty nor moves
    the schedule."""
    from datetime import UTC, datetime, timedelta

    from app.harness.catalog.store import current
    from app.harness.improvement import health

    cat, _ = current(session, "tasks")
    cfg = _cfg(session, router)
    now = datetime.now(UTC)
    for i in range(3):
        _routed(session, router, i, own=_own(intent=("qa", 0.95)), label=_label(intent="qa"),
                started=now - timedelta(days=2, minutes=i))
    _collect(session, cfg)
    scheduled = health.produce(session, cfg, cat, trigger="schedule", actor="worker", now=now)
    manual = health.produce(session, cfg, cat, trigger="manual", actor="a", now=now + timedelta(minutes=30))
    assert scheduled.body["runs"] == manual.body["runs"] == 3
    assert manual.window_end - manual.window_start == timedelta(days=7)
    assert cfg.last_report_at == now  # only the scheduled report moves the schedule
    later = health.produce(session, cfg, cat, trigger="schedule", actor="worker", now=now + timedelta(days=7))
    assert later.window_start == now  # and the next scheduled report starts where the last one ended
