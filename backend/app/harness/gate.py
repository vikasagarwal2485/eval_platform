"""Evaluation gates (spec `agent-harness-governance`, "Promotion can be gated on an evaluation suite"; design.md D13).

A gate replays a test suite's cases (optionally only some categories) against the *staged* revision in test mode -
so on its own candidate models, and never as live traffic - one case at a time, and scores each case that has an
expected answer with the platform's existing deterministic reference scoring (`app/core/scoring`). Cases without an
expected answer are `unscored` and excluded from the pass rate; a gate with no scored case fails rather than passing
vacuously. While a benchmark run is measuring, the gate waits (the same signal live evaluation waits on), so it never
disturbs a measurement. Progress and the verdict, with per-case outcomes, are stored on the revision.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select

from app.core.scoring.classification import score_classification
from app.core.scoring.reasoning import score_reasoning
from app.harness import audit, governance
from app.harness.runtime import HarnessRuntime, InvokeRejected
from app.harness.spec import AgentSpec
from app.models import Agent, AgentSpecRevision, Suite, TestCase, utcnow

log = logging.getLogger(__name__)
POLL_S = 1.0


def score_case(case: TestCase, output: str, status: str) -> tuple[str, float | None, str]:
    """(`passed` | `failed` | `unscored`, value, outcome) for one replayed case."""
    if not case.expected:
        return "unscored", None, "unscored"
    if status != "ok":
        return "failed", 0.0, status
    cfg = case.config or {}
    if case.category == "classification":
        result = score_classification(output, cfg.get("labels", []), case.expected)
    elif case.category == "reasoning":
        result = score_reasoning(output, case.expected, cfg.get("comparison", "text"), cfg.get("tolerance", 0.0))
    else:
        return "unscored", None, "unscored"
    if result.value is None:
        return "unscored", None, result.outcome
    return ("passed" if result.outcome == "correct" else "failed"), result.value, result.outcome


def _set_gate(rt: HarnessRuntime, revision_id: int, gate: dict) -> None:
    with rt.sf() as session:
        rev = session.get(AgentSpecRevision, revision_id)
        rev.gate_result = dict(gate)
        session.commit()


async def run_gate(rt: HarnessRuntime, agent_id: int, number: int, *, actor: str, promote_on_pass: bool,
                   action: str = "promote") -> dict:
    with rt.sf() as session:
        rev = governance.get_revision(session, agent_id, number)
        revision_id = rev.id
        spec = AgentSpec.model_validate(rev.spec)
        cfg = spec.governance.eval_gate
        gate: dict = {
            "status": "waiting", "suite": cfg.suite if cfg else None, "categories": cfg.categories if cfg else [],
            "min_pass_rate": cfg.min_pass_rate if cfg else None, "requested_by": actor,
            "started_at": utcnow().isoformat(), "cases": [], "promote_on_pass": promote_on_pass,
        }
        suite = session.scalar(select(Suite).where(Suite.name == cfg.suite)) if cfg else None
        cases = []
        if suite is not None:
            cases = [c for c in suite.cases if not cfg.categories or c.category in cfg.categories]
            session.expunge_all()
    try:
        if cfg is None or suite is None:
            gate.update(status="error", error="the revision defines no eval_gate suite that exists")
            return gate
        _set_gate(rt, revision_id, gate)
        while rt.is_measuring():
            await asyncio.sleep(POLL_S)
        gate["status"] = "running"
        _set_gate(rt, revision_id, gate)
        passed = scored = 0
        for case in cases:
            while rt.is_measuring():  # never overlap a benchmark measurement, even mid-gate
                gate["status"] = "waiting"
                _set_gate(rt, revision_id, gate)
                await asyncio.sleep(POLL_S)
            gate["status"] = "running"
            try:
                result = await rt.invoke(
                    agent_id, case.prompt, reference=case.expected, mode="test", traffic="gate",
                    session_id=f"gate-{uuid.uuid4().hex}",
                )
                status, output, run_id, error = result.status, result.output, result.run_id, result.error
            except InvokeRejected as exc:
                status, output, run_id, error = "error", "", None, exc.message
            verdict, value, outcome = score_case(case, output, status)
            if verdict != "unscored":
                scored += 1
                passed += verdict == "passed"
            gate["cases"].append({
                "case_id": case.id, "title": case.title, "category": case.category, "verdict": verdict,
                "value": value, "outcome": outcome, "status": status, "run_id": run_id, "error": error,
            })
            _set_gate(rt, revision_id, gate)
        gate.update(scored=scored, passed=passed, unscored=len(cases) - scored,
                    pass_rate=(passed / scored) if scored else None, finished_at=utcnow().isoformat())
        if scored == 0:
            gate.update(status="failed", reason="no case with an expected answer was scored")
        else:
            gate["status"] = "passed" if gate["pass_rate"] >= cfg.min_pass_rate else "failed"
    except asyncio.CancelledError:
        gate.update(status="error", error="the gate was cancelled")
        raise
    except Exception as exc:  # noqa: BLE001 - a gate failure is a verdict, never a crash
        log.exception("evaluation gate for agent %s revision %s failed", agent_id, number)
        gate.update(status="error", error=str(exc))
    finally:
        _finish(rt, agent_id, revision_id, number, gate, actor=actor, promote_on_pass=promote_on_pass, action=action)
    return gate


def _finish(rt: HarnessRuntime, agent_id: int, revision_id: int, number: int, gate: dict, *, actor: str,
            promote_on_pass: bool, action: str) -> None:
    with rt.sf() as session:
        rev = session.get(AgentSpecRevision, revision_id)
        rev.gate_result = dict(gate)
        audit.record(
            session, actor=actor, action="revision.gate", target_type="agent", target_id=agent_id,
            details={"revision": number, "verdict": gate.get("status"), "pass_rate": gate.get("pass_rate"),
                     "min_pass_rate": gate.get("min_pass_rate")},
        )
        if gate.get("status") == "passed" and promote_on_pass and rev.status == "staged":
            agent = session.get(Agent, agent_id)
            try:
                governance.activate(session, agent, rev, actor=actor, settings=rt.settings, action=action, gate=gate)
                rev.gate_result = {**gate, "promoted": True}
            except Exception as exc:  # noqa: BLE001
                log.exception("promotion after a passing gate failed")
                rev.gate_result = {**gate, "promoted": False, "promotion_error": str(exc)}
        session.commit()
