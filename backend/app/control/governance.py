"""An external agent's governance settings (add-shared-control-plane D5, spec `agent-registry`).

An external agent has a data classification, an enforcement mode (never below the org baseline's
`min_external_enforcement`), a policy fallback model per declared key, and a connector allowlist. They are validated
here, applied to the agent row, and every change is audited as `agent.governance.update`, with the values before and
after. A hosted agent's governance comes from its active spec revision, never from these fields.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.harness import audit
from app.models import Agent
from app.providers.refs import parse_ref

DataClassification = Literal["public", "internal", "confidential", "restricted"]
EnforcementMode = Literal["monitor", "enforce"]
MODE_RANK = {"monitor": 0, "enforce": 1}
FIELDS = ("data_classification", "enforcement_mode", "policy_fallbacks", "connector_allowlist")


class GovernanceIn(BaseModel):
    """The governance fields of a registration or a settings update; `None` leaves a field unchanged."""

    model_config = ConfigDict(extra="forbid")

    data_classification: DataClassification | None = None
    enforcement_mode: EnforcementMode | None = None
    policy_fallbacks: dict[str, str] | None = Field(
        default=None, description="Declared key -> the model used when the key's provider is not allowed.")
    connector_allowlist: list[str] | None = None

    def given(self) -> dict[str, Any]:
        return {f: getattr(self, f) for f in FIELDS if getattr(self, f) is not None}


class GovernanceInvalid(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def current(agent: Agent) -> dict[str, Any]:
    return {
        "data_classification": agent.data_classification or "internal",
        "enforcement_mode": agent.enforcement_mode or "enforce",
        "policy_fallbacks": dict(agent.policy_fallbacks or {}),
        "connector_allowlist": list(agent.connector_allowlist or []),
    }


def validate(session: Session, values: dict[str, Any], *, declared_models: dict) -> None:
    """Raises `GovernanceInvalid` for a mode below the org floor, a fallback for an undeclared key or with an invalid
    reference, or a connector that is unknown or not allowed by the org baseline."""
    from app.harness import connectors as connector_mod
    from app.harness.org_policy import current_baseline

    org = current_baseline(session)
    mode = values.get("enforcement_mode")
    if mode is not None and MODE_RANK[mode] < MODE_RANK[org.min_external_enforcement]:
        raise GovernanceInvalid(
            "below_org_minimum",
            f"enforcement mode '{mode}' is below the org minimum '{org.min_external_enforcement}' for external agents")
    for key, ref in (values.get("policy_fallbacks") or {}).items():
        if key not in (declared_models or {}):
            raise GovernanceInvalid("invalid_settings", f"policy_fallbacks['{key}']: '{key}' is not a declared model")
        try:
            parse_ref(ref)
        except ValueError as exc:
            raise GovernanceInvalid("invalid_settings", f"policy_fallbacks['{key}']: {exc}") from None
    for name in values.get("connector_allowlist") or []:
        if connector_mod.get_by_name(session, name) is None:
            raise GovernanceInvalid("invalid_settings", f"connector_allowlist: no connector named '{name}' is registered")
        if not org.connector_allowed(name):
            raise GovernanceInvalid("invalid_settings", f"connector_allowlist: the org baseline does not allow '{name}'")


def fallback_refs(values: dict[str, Any]) -> list[str]:
    """The policy fallback models, which need data-sharing acknowledgments like any declared model."""
    return list((values.get("policy_fallbacks") or {}).values())


def apply(session: Session, agent: Agent, values: dict[str, Any], *, actor: str | None, created: bool = False) -> bool:
    """Sets `values` on `agent` and audits the change (before and after). Returns whether anything changed."""
    before = None if created else current(agent)
    for field, value in values.items():
        setattr(agent, field, value)
    after = current(agent)
    if before == after:
        return False
    changed = after if before is None else {f: after[f] for f in FIELDS if before[f] != after[f]}
    audit.record(session, actor=actor, action="agent.governance.update", target_type="agent", target_id=agent.id,
                 details={"name": agent.name, "created": created,
                          "before": None if before is None else {f: before[f] for f in changed},
                          "after": changed})
    session.flush()
    return True


def effective_mode(agent: Agent, org) -> str:
    """The mode the control plane applies: the agent's own, never below the org baseline's floor (an agent left in
    `monitor` when the floor was raised is enforced)."""
    return mode_with_floor(agent.enforcement_mode or "enforce", org)


def mode_with_floor(mode: str, org) -> str:
    return mode if MODE_RANK[mode] >= MODE_RANK[org.min_external_enforcement] else org.min_external_enforcement


def floor_impact(session: Session, new_floor: str, old_floor: str) -> list[dict[str, Any]]:
    """Raising the floor to `enforce`: every external agent in `monitor` mode with would-deny decisions in the last 7
    days, and how many (design.md D5) - the calls that raise would start refusing."""
    from datetime import timedelta

    from sqlalchemy import func, select

    from app.models import ControlDecision, utcnow

    if not (new_floor == "enforce" and old_floor == "monitor"):
        return []
    since = utcnow() - timedelta(days=7)
    rows = session.execute(
        select(Agent.id, Agent.name, func.count(ControlDecision.id))
        .join(ControlDecision, ControlDecision.agent_id == Agent.id)
        .where(Agent.enforcement_mode == "monitor", ControlDecision.would_decision == "deny",
               ControlDecision.ts >= since)
        .group_by(Agent.id, Agent.name)).all()
    return [{"agent_id": i, "agent": n, "would_deny": c} for i, n, c in rows]


def out(agent: Agent) -> dict[str, Any] | None:
    """The governance block of an agent's API representation (None for a hosted agent)."""
    if (agent.runtime or "external") == "hosted":
        return None
    return current(agent)
