"""What a catalog router's improvement loop works with, read from its active revision."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.gateway_sync import custom_kind_endpoint
from app.harness.spec import AgentSpec, RouterDriver
from app.models import Agent, AgentSpecRevision
from app.schemas import declared_model_ref


@dataclass(frozen=True)
class RouterModels:
    spec: AgentSpec
    classifier: str | None  # the classifier slot's model reference
    classifier_endpoint: str | None  # its base URL when it is a custom-kind classifier
    routing: str | None


def active_spec(session: Session, agent: Agent) -> AgentSpec | None:
    rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id,
                                                         AgentSpecRevision.status == "active"))
    return AgentSpec.model_validate(rev.spec) if rev is not None else None


def _ref(spec: AgentSpec, key: str | None) -> str | None:
    if key is None:
        return None
    for _path, k, entry in spec.model_entries():
        if k == key:
            try:
                return declared_model_ref(entry)
            except (KeyError, TypeError):
                return None
    return None


def router_models(session: Session, agent: Agent) -> RouterModels | None:
    """None when the agent has no active revision or is not a catalog router."""
    spec = active_spec(session, agent)
    if spec is None or not isinstance(spec.driver, RouterDriver) or spec.driver.rules is None:
        return None
    classifier = _ref(spec, spec.driver.classifier)
    endpoint = custom_kind_endpoint(session, classifier) if classifier else None
    return RouterModels(
        spec=spec, classifier=classifier, classifier_endpoint=(endpoint or {}).get("base_url"),
        routing=_ref(spec, spec.driver.routing_model),
    )


async def taxonomy_hash(base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    """The routing taxonomy the classifier serves (`GET /taxonomy` -> `hash`), or None when it does not say."""
    try:
        async with httpx.AsyncClient(timeout=5.0, transport=transport) as client:
            resp = await client.get(f"{base_url.rstrip('/')}/taxonomy")
            if resp.status_code == 200:
                value = resp.json().get("hash")
                return value if isinstance(value, str) else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return None
