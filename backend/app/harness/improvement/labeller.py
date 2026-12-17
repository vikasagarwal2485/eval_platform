"""Qualifying a labeller model with an uploaded llms `route_eval` report (design.md D9).

The platform does not run the routing evaluation - its gold set lives in llms. It reads the uploaded JSON, picks the
labeller's backend, and recomputes the acceptance gates from the measured values against the spec's fixed bars (a
report's own `met` flags use whatever targets its run was given, so they are not trusted).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.eligibility import same_model
from app.harness import audit
from app.models import HarnessLabellerReport, iso_utc

# spec `classifier-improvement-loop`, "The loop is enabled per router, only with a qualified labeller"
GATES = {"intent_macro_f1": 0.85, "label_macro_f1": 0.80, "difficulty_exact": 0.70, "difficulty_within_one": 0.95}


class ReportRejected(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _values(backend: dict) -> dict[str, float | None]:
    fields = backend.get("fields") or {}
    difficulty = backend.get("difficulty") or {}

    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    return {
        "intent_macro_f1": num((fields.get("intent") or {}).get("macro_f1")),
        "label_macro_f1": num((fields.get("label") or {}).get("macro_f1")),
        "difficulty_exact": num(difficulty.get("exact")),
        "difficulty_within_one": num(difficulty.get("within_one")),
    }


def evaluate(report: dict, model: str | None = None) -> tuple[str, str, dict, bool, dict]:
    """(backend name, taxonomy hash, gates, passed, backend) for the labeller's backend in `report`."""
    if not isinstance(report, dict) or not isinstance(report.get("backends"), dict):
        raise ReportRejected("invalid_report", "not a routing-evaluation report: it has no `backends`")
    taxonomy = report.get("taxonomy_hash")
    if not isinstance(taxonomy, str) or not taxonomy:
        raise ReportRejected("invalid_report", "the report does not name its taxonomy (`taxonomy_hash`)")
    names = [n for n in report["backends"] if n != "classifier"]
    if model is not None:
        names = [n for n in names if same_model(n, model)]
    if len(names) != 1:
        wanted = f" for model '{model}'" if model else ""
        raise ReportRejected("no_backend", f"the report has {len(names)} chat-model backends{wanted}; expected one")
    name = names[0]
    backend = report["backends"][name]
    gates = {}
    for target, needed in GATES.items():
        value = _values(backend)[target]
        gates[target] = {"value": value, "needed": needed, "met": value is not None and value >= needed}
    return name, taxonomy, gates, all(g["met"] for g in gates.values()), backend


def record(session: Session, report: dict, *, model: str | None, actor: str) -> HarnessLabellerReport:
    name, taxonomy, gates, passed, backend = evaluate(report, model)
    row = HarnessLabellerReport(model=name, taxonomy_hash=taxonomy, gates=gates, passed=passed,
                                report={"fields": backend.get("fields"), "difficulty": backend.get("difficulty"),
                                        "gold_rows": report.get("gold_rows")},
                                uploaded_by=actor)
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="improvement.labeller_report", target_type="model", target_id=name,
                 details={"report_id": row.id, "passed": passed, "taxonomy_hash": taxonomy})
    return row


def qualifying(session: Session, labeller: str, taxonomy: str) -> HarnessLabellerReport | None:
    """The newest report for `labeller` on `taxonomy`, whether or not it passed (the caller says why not)."""
    rows = session.scalars(select(HarnessLabellerReport).where(HarnessLabellerReport.taxonomy_hash == taxonomy)
                           .order_by(HarnessLabellerReport.id.desc()))
    from app.repo import ollama_provider_names

    local = ollama_provider_names(session)
    return next((r for r in rows if same_model(r.model, labeller, local_providers=local)), None)


def out(row: HarnessLabellerReport) -> dict:
    return {"id": row.id, "model": row.model, "taxonomy_hash": row.taxonomy_hash, "gates": row.gates,
            "passed": row.passed, "uploaded_by": row.uploaded_by, "created_at": iso_utc(row.created_at)}
