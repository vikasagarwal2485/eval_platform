"""An external router's platform-held control key (add-shared-control-plane D8)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.gateway_sync import mint_virtual_key
from app.core.secrets import encrypt
from app.models import Agent


def needs_control_key(agent: Agent) -> bool:
    return (agent.runtime or "external") == "external" and agent.kind == "router"


def ensure_control_key(session: Session, agent: Agent, settings) -> dict:
    """Mints the router's control key, scoped to its own gateway groups, and stores it encrypted. Returns the mint
    result (never the key). A non-router or hosted agent has none."""
    if not needs_control_key(agent):
        return {"status": "skipped", "detail": "only an external router-kind agent has a control key"}
    if not settings.playground_secret_key:
        return {"status": "skipped", "detail": "EVAL_SECRET_KEY is not set, so the key could not be stored"}
    result = mint_virtual_key(session, agent, settings, control=True)
    if result.key:
        agent.control_key_enc = encrypt(result.key, secret_key=settings.playground_secret_key)
        session.flush()
    return result.as_dict()
