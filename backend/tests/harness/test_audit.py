"""`add-config-first-agent-harness` task 1.6: the audit log is append-only and never stores a secret."""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.api.deps import get_actor
from app.harness import audit


def test_events_are_written_and_listed(session):
    audit.record(session, actor="ops@x", action="revision.promote", target_type="agent", target_id=7, details={"n": 3})
    audit.record(session, actor=None, action="connector.create", target_type="connector", target_id="kb")
    events = audit.list_events(session)
    assert [e.action for e in events] == ["connector.create", "revision.promote"]
    assert events[0].actor == "unknown"
    assert audit.list_events(session, target_type="agent", target_id="7")[0].details == {"n": 3}


def test_no_update_or_delete_function_exists():
    public = {name for name in dir(audit) if not name.startswith("_")}
    assert not {n for n in public if any(w in n for w in ("update", "delete", "remove", "edit", "purge"))}


def test_secret_looking_details_are_dropped(session):
    e = audit.record(
        session,
        actor="a",
        action="connector.update",
        target_type="connector",
        target_id="x",
        details={"api_key": "sk-123", "credential_env": {"TOKEN": "KB_TOKEN"}, "nested": {"password": "p", "ok": 1}},
    )
    assert e.details == {"credential_env": {"TOKEN": "KB_TOKEN"}, "nested": {"ok": 1}}


def test_actor_header_defaults_to_unknown():
    app = FastAPI()

    @app.get("/who")
    def who(actor: str = Depends(get_actor)):
        return {"actor": actor}

    c = TestClient(app)
    assert c.get("/who").json() == {"actor": "unknown"}
    assert c.get("/who", headers={"X-Actor": "alice"}).json() == {"actor": "alice"}
