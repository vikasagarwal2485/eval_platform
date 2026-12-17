"""Shared helpers for the control-plane tests (add-shared-control-plane)."""

from __future__ import annotations

from app.models import Agent


def external_agent(session, name="ext-bot", *, declared=None, classification="internal", mode="enforce",
                   fallbacks=None, connectors=None, kind="chatbot") -> Agent:
    agent = Agent(name=name, kind=kind, declared_models=declared or {"default": "qwen3:8b"}, status="active",
                  token_hash="h-" + name, token_prefix="p", eval_config={}, provider_acks={},
                  handoff_agent_names=[], runtime="external", data_classification=classification,
                  enforcement_mode=mode, policy_fallbacks=fallbacks or {}, connector_allowlist=connectors or [])
    session.add(agent)
    session.flush()
    return agent


def promote_governance(client, agent_id: int, actor: str = "ops", **fields):
    """Sets an external agent's governance the only way it changes (add-external-agent-policy-specs): a new
    revision of its governance spec - the active one with `fields` replaced - staged and promoted. Returns the
    promote response."""
    revs = client.get(f"/api/harness/agents/{agent_id}/revisions").json()
    active = next(r for r in revs if r["status"] == "active")
    spec = {**client.get(f"/api/harness/agents/{agent_id}/revisions/{active['number']}").json()["spec"], **fields}
    created = client.post(f"/api/harness/agents/{agent_id}/revisions", json={"spec": spec},
                          headers={"X-Actor": actor})
    if created.status_code >= 400:
        return created
    number = created.json()["number"]
    staged = client.post(f"/api/harness/agents/{agent_id}/revisions/{number}/stage", headers={"X-Actor": actor})
    if staged.status_code >= 400:
        return staged
    return client.post(f"/api/harness/agents/{agent_id}/revisions/{number}/promote", headers={"X-Actor": actor})
