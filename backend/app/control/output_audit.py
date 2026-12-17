"""The audit-only `output` check of an external turn (openspec change `add-external-agent-policy-specs`, design.md
D8; spec `trace-ingestion`, "An external turn's output is audited against output policies").

When an external turn ends, its reported output is run through the org baseline's `output` policies, then those of
the governance revision the turn ran under. The platform cannot stop the user from seeing an answer it only hears
about afterwards, so nothing here blocks or rejects:

- a `redact` replaces the matched text in the **stored** output (evaluation then judges the stored copy) and marks
  the turn `output_redacted`;
- a `deny` flags the turn (`output_policy_violation`) and keeps the stored output;
- every finding is recorded on the turn's `governance_detail.output_findings` - policy, source, action, types and
  counts, never the matched text.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness.policies import PolicyEngine
from app.harness.spec import ExternalGovernanceSpec
from app.models import Agent, AgentSpecRevision, AgentTurn


def _revision_spec(session: Session, agent: Agent, turn: AgentTurn) -> ExternalGovernanceSpec:
    from app.control import governance_spec

    if turn.governance_revision is not None:
        rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id,
                                                             AgentSpecRevision.number == turn.governance_revision))
        if rev is not None and (rev.spec or {}).get("kind") == "ExternalGovernanceSpec":
            return ExternalGovernanceSpec.model_validate(rev.spec)
    return governance_spec.resolve(session, agent).spec


def audit_output(session: Session, agent: Agent, turn: AgentTurn) -> list[dict]:
    """Runs the `output` policies over `turn.output` and records the findings; returns them."""
    from app.harness.org_policy import current_baseline

    if (agent.runtime or "external") == "hosted" or not turn.output:
        return []
    org = current_baseline(session)
    spec = _revision_spec(session, agent, turn)
    engine = PolicyEngine(org.policies, list(spec.policies))
    if not engine.has("output"):
        return []
    result = engine.run("output", turn.output)
    findings = []
    for d in engine.decisions:
        if d.hook != "output":
            continue
        meta = d.meta or {}
        findings.append({"policy_id": d.policy_id, "source": d.source, "action": d.decision, "audit_only": True,
                         "types": list(meta.get("types") or []), "counts": dict(meta.get("counts") or {}),
                         "reason": d.reason})
    if not findings:
        return []
    detail = dict(turn.governance_detail or {})
    detail["output_findings"] = findings
    if result.denied is None and result.text != turn.output:
        turn.output = result.text
        detail["output_redacted"] = True
    violations = [f["policy_id"] for f in findings if f["action"] == "deny"]
    if violations:
        detail["output_policy_violation"] = violations
    turn.governance_detail = detail
    session.flush()
    return findings
