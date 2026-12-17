"""The org baseline policy (spec `agent-harness-policies`, "An org baseline policy constrains every hosted agent").

One versioned document, stored as append-only rows in `harness_org_policy` (the highest version is in force),
seeded from the repository's `harness/org-baseline.yaml` on first start. It carries org-wide policies (evaluated
before every agent's own), required policy ids, budget caps, the connectors agents may use and, per data
classification, the model providers they may use. Changing it is audited, applies to the next turn of every hosted
agent, and the compliance report lists every active revision the new baseline would reject.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.harness import audit
from app.harness.hashing import content_hash
from app.harness.spec import Policy
from app.models import HarnessOrgPolicy, utcnow

BASELINE_FILE = Path(__file__).resolve().parents[3] / "harness" / "org-baseline.yaml"


class BudgetCaps(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_llm_calls: int | None = Field(default=None, ge=1)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)
    timeout_s: float | None = Field(default=None, gt=0)
    max_handoff_depth: int | None = Field(default=None, ge=0)
    max_concurrent_turns: int | None = Field(default=None, ge=1)
    # add-tiered-model-routing (spec `agent-harness-tier-learning`): bounds every spec's per-turn tier cost
    # ceiling. Omitted from the stored form while unset, so existing baseline versions keep their hash.
    max_cost_per_turn_usd: float | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)


class OrgBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policies: list[Policy] = []
    required_policies: list[str] = []
    budget_caps: BudgetCaps = BudgetCaps()
    allowed_connectors: list[str] = ["*"]
    allowed_providers: dict[str, list[str]] = {
        "public": ["*"],
        "internal": ["*"],
        "confidential": ["*"],
        "restricted": ["*"],
    }
    require_gate_on_promote: bool = False
    require_gate_on_rollback: bool = False
    # add-shared-control-plane (design.md D5, D8). The lowest enforcement mode an external agent may have: shipped as
    # `enforce`. And whether every router-kind agent, of either runtime, must route through the shared task catalog.
    # Both are omitted from the stored form at their defaults, so existing baseline versions keep their hash.
    min_external_enforcement: Literal["monitor", "enforce"] = Field(
        default="enforce", exclude_if=lambda v: v == "enforce")
    require_catalog_routing: bool = Field(default=False, exclude_if=lambda v: not v)

    def connector_allowed(self, name: str) -> bool:
        return "*" in self.allowed_connectors or name in self.allowed_connectors

    def provider_allowed(self, classification: str, provider_tags: set[str]) -> bool:
        """`provider_tags` names the provider a model reference resolves to in every way an entry may name it:
        its registered name, plus `local` or `custom` for those kinds."""
        allowed = self.allowed_providers.get(classification)
        if allowed is None:
            return False  # a classification the baseline does not mention allows nothing
        return "*" in allowed or bool(provider_tags & set(allowed))


def load_baseline_file(path: Path = BASELINE_FILE) -> OrgBaseline:
    if not path.exists():
        return OrgBaseline()
    return OrgBaseline.model_validate(yaml.safe_load(path.read_text()) or {})


# ------------------------------------------------------------------ store
def _latest_row(session: Session) -> HarnessOrgPolicy | None:
    return session.scalar(select(HarnessOrgPolicy).order_by(HarnessOrgPolicy.version.desc()).limit(1))


def ensure_seeded(session: Session, path: Path = BASELINE_FILE) -> HarnessOrgPolicy:
    """Stores version 1 from the shipped baseline file when no version exists yet (first start). Idempotent."""
    row = _latest_row(session)
    if row is not None:
        return row
    baseline = load_baseline_file(path)
    doc = baseline.model_dump(mode="json")
    row = HarnessOrgPolicy(version=1, policy=doc, policy_hash=content_hash(doc), updated_by="seed")
    session.add(row)
    session.flush()
    audit.record(
        session, actor="seed", action="org_policy.seed", target_type="org_policy", target_id="1",
        details={"version": 1, "policy_hash": row.policy_hash},
    )
    return row


def current(session: Session) -> tuple[OrgBaseline, HarnessOrgPolicy]:
    row = ensure_seeded(session)
    return OrgBaseline.model_validate(row.policy), row


def current_baseline(session: Session) -> OrgBaseline:
    return current(session)[0]


def update(session: Session, doc: dict[str, Any], *, actor: str) -> HarnessOrgPolicy:
    """Validates and stores `doc` as the next version (a no-op returning the current row when its content hash is
    unchanged). Raises pydantic's `ValidationError` for an invalid document."""
    baseline = OrgBaseline.model_validate(doc)
    normalised = baseline.model_dump(mode="json")
    new_hash = content_hash(normalised)
    latest = ensure_seeded(session)
    if latest.policy_hash == new_hash:
        return latest
    version = (session.scalar(select(func.max(HarnessOrgPolicy.version))) or 0) + 1
    row = HarnessOrgPolicy(
        version=version, policy=normalised, policy_hash=new_hash, updated_by=actor, updated_at=utcnow()
    )
    session.add(row)
    session.flush()
    audit.record(
        session, actor=actor, action="org_policy.update", target_type="org_policy", target_id=str(version),
        details={"version": version, "previous_version": latest.version, "policy_hash": new_hash},
    )
    return row


def row_out(row: HarnessOrgPolicy) -> dict:
    return {
        "version": row.version,
        "policy": row.policy,
        "policy_yaml": yaml.safe_dump(row.policy, sort_keys=False, allow_unicode=True, width=110),
        "policy_hash": row.policy_hash,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "updated_by": row.updated_by,
    }


# ------------------------------------------------------------------ compliance
def compliance_report(session: Session, settings=None, *, baseline: OrgBaseline | None = None) -> dict:
    """Which active (and staged) revisions the baseline would reject, with their issues, plus candidate gateway
    groups no staged revision accounts for (design.md Risks: interrupted staging). A revision that is out of
    compliance keeps running - its turns are bounded by the new caps - until its owner fixes it."""
    from app.core.gateway_sync import agent_slug, list_model_group_names
    from app.harness.spec import AgentSpec
    from app.harness.validate import platform_issues
    from app.models import Agent, AgentSpecRevision

    org = baseline or current_baseline(session)
    out_of_compliance: list[dict] = []
    staged_slugs: set[str] = set()
    rows = session.execute(
        select(Agent, AgentSpecRevision)
        .join(AgentSpecRevision, AgentSpecRevision.agent_id == Agent.id)
        .where(AgentSpecRevision.status.in_(("active", "staged")), Agent.runtime == "hosted")
        .order_by(Agent.name)
    )
    for agent, rev in rows:
        if rev.status == "staged":
            staged_slugs.add(agent_slug(agent.name))
        spec = AgentSpec.model_validate(rev.spec)
        issues = platform_issues(session, spec, org, agent_name=agent.name)
        if issues:
            out_of_compliance.append(
                {
                    "agent_id": agent.id,
                    "agent": agent.name,
                    "revision": rev.number,
                    "status": rev.status,
                    "issues": [i.as_dict() for i in issues],
                }
            )
    orphaned: list[str] | None = None
    if settings is not None:
        names = list_model_group_names(settings)
        if names is not None:
            orphaned = sorted(
                n for n in names if "__candidate__" in n and n.split("__candidate__", 1)[0] not in staged_slugs
            )
    _, row = current(session)
    return {
        "version": row.version,
        "out_of_compliance": out_of_compliance,
        "orphaned_candidate_groups": orphaned,
    }
