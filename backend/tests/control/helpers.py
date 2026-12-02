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
