"""Enabling a router's improvement loop, with every precondition, and its settings (spec `classifier-improvement-loop`,
"The loop is enabled per router, only with a qualified labeller")."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session

from app.control.classification import LEVELS
from app.core.eligibility import same_model
from app.harness import audit
from app.harness.improvement import labeller as labeller_mod
from app.harness.improvement.router import router_models, taxonomy_hash
from app.models import Agent, HarnessImprovementConfig, iso_utc, utcnow
from app.repo import ollama_provider_names


@dataclass
class Settings:
    schedule_days: int = 7
    audit_rate: float = 0.02
    max_classification: str = "confidential"
    labeller: str | None = None  # one of the router's evaluators (design.md D13); None: the first that qualifies

    def problems(self) -> list[dict]:
        out = []
        if not 1 <= self.schedule_days <= 90:
            out.append({"condition": "schedule_days", "message": "the schedule must be 1 to 90 days"})
        if not 0 <= self.audit_rate <= 1:
            out.append({"condition": "audit_rate", "message": "the audit rate must lie in [0, 1]"})
        if self.max_classification not in LEVELS:
            out.append({"condition": "max_classification",
                        "message": f"the classification limit must be one of {', '.join(LEVELS)}"})
        return out


class EnableRefused(ValueError):
    def __init__(self, unmet: list[dict]):
        super().__init__("; ".join(u["message"] for u in unmet))
        self.unmet = unmet


def get(session: Session, agent_id: int) -> HarnessImprovementConfig | None:
    return session.get(HarnessImprovementConfig, agent_id)


def _gate_problem(report, model: str) -> dict | None:
    if report is None:
        return {"condition": "labeller_report", "model": model,
                "message": f"no routing-evaluation report for '{model}' on this taxonomy"}
    if not report.passed:
        missed = ", ".join(f"{k} {g['value']} (needs {g['needed']})" for k, g in report.gates.items() if not g["met"])
        return {"condition": "labeller_gates", "report_id": report.id, "model": model,
                "message": f"'{model}' misses the labeller gates: {missed}"}
    return None


async def preconditions(session: Session, agent: Agent, *, labeller: str | None = None,
                        transport: httpx.AsyncBaseTransport | None = None) -> tuple[list[dict], dict]:
    """Every unmet condition (empty when the loop may be enabled), and what was checked - including the labeller
    chosen among the router's evaluators (design.md D13)."""
    unmet: list[dict] = []
    models = router_models(session, agent)
    if models is None:
        return [{"condition": "catalog_router",
                 "message": f"'{agent.name}' is not a catalog router: a hosted router needs an active "
                            "revision of one, an external router a declared classification model"}], {}
    evaluators = list((agent.eval_config or {}).get("evaluators") or [])
    facts: dict = {"classifier": models.classifier, "routing": models.routing, "evaluators": evaluators,
                   "labeller": None}
    if models.classifier_endpoint is None:
        unmet.append({"condition": "custom_classifier",
                      "message": f"the classifier slot's model '{models.classifier}' is not a custom-kind classifier"})
    taxonomy = None
    if models.classifier_endpoint is not None:
        taxonomy = await taxonomy_hash(models.classifier_endpoint, transport=transport)
        facts["taxonomy_hash"] = taxonomy
        if taxonomy is None:
            unmet.append({"condition": "taxonomy", "message": "the classifier does not report its routing taxonomy"})
    if not evaluators:
        unmet.append({"condition": "evaluator",
                      "message": "the router has no evaluator configured; the labeller is one of its evaluators"})
        return unmet, facts
    local = ollama_provider_names(session)
    if labeller is not None and not any(same_model(labeller, e, local_providers=local) for e in evaluators):
        unmet.append({"condition": "labeller_not_evaluator",
                      "message": f"the labeller must be one of the router's evaluators ({', '.join(evaluators)}); "
                                 f"'{labeller}' is not"})
        return unmet, facts
    if taxonomy is None:
        return unmet, facts
    candidates = [labeller] if labeller is not None else evaluators
    problems = []
    for model in candidates:
        report = labeller_mod.qualifying(session, model, taxonomy)
        problem = _gate_problem(report, model)
        if problem is None:
            facts["labeller"], facts["labeller_report_id"] = model, report.id
            break
        problems.append(problem)
    else:
        unmet += problems
    return unmet, facts


async def enable(session: Session, agent: Agent, settings: Settings, *, actor: str,
                 transport: httpx.AsyncBaseTransport | None = None) -> HarnessImprovementConfig:
    unmet, facts = await preconditions(session, agent, labeller=settings.labeller, transport=transport)
    unmet += settings.problems()
    if unmet:
        raise EnableRefused(unmet)
    row = get(session, agent.id) or HarnessImprovementConfig(agent_id=agent.id)
    row.enabled = True
    row.labeller = facts["labeller"]
    row.schedule_days, row.audit_rate = settings.schedule_days, settings.audit_rate
    row.max_classification = settings.max_classification
    row.updated_by, row.updated_at = actor, utcnow()
    session.add(row)
    audit.record(session, actor=actor, action="improvement.enable", target_type="agent", target_id=agent.id,
                 details={**facts, "schedule_days": settings.schedule_days, "audit_rate": settings.audit_rate,
                          "max_classification": settings.max_classification})
    return row


def disable(session: Session, agent: Agent, *, actor: str) -> HarnessImprovementConfig | None:
    """Stops collection and reports; the rows already collected stay."""
    row = get(session, agent.id)
    if row is None or not row.enabled:
        return row
    row.enabled, row.updated_by, row.updated_at = False, actor, utcnow()
    audit.record(session, actor=actor, action="improvement.disable", target_type="agent", target_id=agent.id)
    return row


def out(row: HarnessImprovementConfig | None) -> dict:
    if row is None:
        return {"enabled": False}
    return {"enabled": row.enabled, "labeller": row.labeller, "schedule_days": row.schedule_days, "audit_rate": row.audit_rate,
            "max_classification": row.max_classification, "updated_by": row.updated_by,
            "last_report_at": iso_utc(row.last_report_at)}
