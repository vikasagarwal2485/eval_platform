"""add-human-handoff-ledger task 1.2: human hand-off destinations in the org baseline (spec `human-handoff`, "Human
hand-off destinations are a versioned, audited platform resource")."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.harness import audit, connectors, org_policy
from app.harness.hashing import content_hash
from app.main import create_app
from tests.fakes import FakeOllama
from tests.harness.fakes import settings


@pytest.fixture
def client(session_factory):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        yield c

HELPDESK = connectors.ConnectorIn(
    name="helpdesk", transport="mcp_stdio",
    stdio={"interpreter": "backend", "args": ["-m", "harness.connectors.helpdesk.server"], "cwd": "."},
    tools=["create_ticket"], timeout_s=30,
)


def _dest(**kw) -> dict:
    return {"id": "billing-support", "channel": "ticket", "max_classification": "confidential",
            "unredacted": ["person", "email"], "delivery": "helpdesk.create_ticket", **kw}


def _doc(session, *destinations) -> dict:
    doc = org_policy.current_baseline(session).model_dump(mode="json")
    doc["human_handoff"] = {"destinations": list(destinations)}
    return doc


def test_a_destination_is_added_versioned_and_audited(session):
    connectors.create(session, HELPDESK, actor="ops")
    org_policy.ensure_seeded(session)
    row = org_policy.update(session, _doc(session, _dest()), actor="ops")
    baseline = org_policy.current_baseline(session)
    dest = baseline.destination("billing-support")
    assert row.version == 2 and dest is not None
    assert dest.delivery_tool() == ("helpdesk", "create_ticket")
    assert baseline.destination_ids() == {"billing-support"}
    assert audit.list_events(session, target_type="org_policy")[0].action == "org_policy.update"


def test_an_unregistered_delivery_tool_is_rejected(session):
    org_policy.ensure_seeded(session)
    with pytest.raises(org_policy.BaselineInvalid) as exc:
        org_policy.update(session, _doc(session, _dest(delivery="crm.open_case")), actor="ops")
    assert exc.value.errors == [{"path": "human_handoff.destinations.0.delivery",
                                 "message": "connector 'crm' is not registered"}]
    assert org_policy.current(session)[1].version == 1


def test_a_tool_off_the_connector_allowlist_is_rejected(session):
    connectors.create(session, HELPDESK, actor="ops")
    org_policy.ensure_seeded(session)
    with pytest.raises(org_policy.BaselineInvalid):
        org_policy.update(session, _doc(session, _dest(delivery="helpdesk.delete_ticket")), actor="ops")


def test_agent_delivery_needs_no_connector(session):
    org_policy.ensure_seeded(session)
    org_policy.update(session, _doc(session, _dest(delivery="agent")), actor="ops")
    assert org_policy.current_baseline(session).destination("billing-support").delivery_tool() is None


@pytest.mark.parametrize("bad", [
    {"channel": "fax"},
    {"max_classification": "secret"},
    {"unredacted": ["passport"]},
    {"delivery": "nodot"},
    {"id": "Billing Support"},
    {"colour": "blue"},
])
def test_malformed_destinations_are_rejected(session, bad):
    org_policy.ensure_seeded(session)
    with pytest.raises(ValidationError):
        org_policy.update(session, _doc(session, _dest(**bad)), actor="ops")


def test_duplicate_destination_ids_are_rejected(session):
    connectors.create(session, HELPDESK, actor="ops")
    org_policy.ensure_seeded(session)
    with pytest.raises(ValidationError, match="duplicate destination id"):
        org_policy.update(session, _doc(session, _dest(), _dest()), actor="ops")


def test_a_baseline_without_destinations_keeps_its_hash():
    doc = {"policies": [], "required_policies": []}
    before = content_hash(org_policy.OrgBaseline.model_validate(doc).model_dump(mode="json"))
    assert "human_handoff" not in org_policy.OrgBaseline.model_validate(doc).model_dump(mode="json")
    assert before == content_hash(org_policy.OrgBaseline.model_validate(
        {**doc, "human_handoff": None}).model_dump(mode="json"))


def test_the_api_reports_an_unregistered_connector(client):
    doc = client.get("/api/harness/org-policy").json()["policy"]
    doc["human_handoff"] = {"destinations": [_dest(delivery="crm.open_case")]}
    r = client.put("/api/harness/org-policy", json={"policy": doc})
    assert r.status_code == 422
    assert r.json()["detail"]["errors"][0]["path"] == "human_handoff.destinations.0.delivery"
