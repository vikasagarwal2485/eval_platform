"""Suite batches: replay test suites through one hosted agent - one suite (batch) after another, one case at a time.

In `live` mode each case is an ordinary live turn of the active revision: recorded, evaluated by the agent's
evaluators (with the case's expected answer as the reference) and, for a router with the improvement loop on,
labelled. In `test` mode the staged revision answers and the runs stay in the ledger. Each output is also scored
deterministically when the case allows it (`gate.score_case`: classification and reasoning cases with an expected
answer); generation cases are left to the live evaluation.

Cases run strictly one after another so a local model is never asked for two answers at once, and a batch waits while
a benchmark measurement is running. A batch can be cancelled between cases. One batch runs per agent at a time.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.templates import build_prompt
from app.harness.gate import POLL_S, score_case
from app.harness.runtime import HarnessRuntime, InvokeRejected
from app.models import Agent, HarnessSuiteBatch, HarnessSuiteBatchCase, Suite, TestCase, iso_utc, utcnow

log = logging.getLogger(__name__)

ACTIVE = ("pending", "running")
# a case the runtime turns away because it is busy (another turn in flight) is retried, this many times
BUSY_RETRIES, BUSY_WAIT_S = 30, 2.0


class BatchRejected(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def plan_batch(session: Session, rt: HarnessRuntime, agent_id: int, suite_ids: list[int], mode: str) -> list[Suite]:
    """The suites to run, in the order given; raises `BatchRejected` when the batch cannot start."""
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise BatchRejected("not_found", f"agent {agent_id} not found", 404)
    if not suite_ids:
        raise BatchRejected("no_suites", "select at least one suite")
    if len(set(suite_ids)) != len(suite_ids):
        raise BatchRejected("duplicate_suites", "a suite can be selected only once")
    suites = []
    for sid in suite_ids:
        suite = session.get(Suite, sid)
        if suite is None:
            raise BatchRejected("unknown_suite", f"suite {sid} not found")
        if not suite.cases:
            raise BatchRejected("no_cases", f"suite '{suite.name}' has no cases")
        suites.append(suite)
    try:
        rt._plan(agent_id, mode=mode)  # the same checks a turn would fail on: hosted, revision, gateway, key
    except InvokeRejected as exc:
        raise BatchRejected(exc.code, exc.message, exc.http_status) from exc
    running = session.scalar(select(HarnessSuiteBatch).where(
        HarnessSuiteBatch.agent_id == agent_id, HarnessSuiteBatch.status.in_(ACTIVE)))
    if running is not None:
        raise BatchRejected("batch_running", f"batch {running.id} is still running for this agent", 409)
    return suites


def snapshot(suites: list[Suite], format_prompts: bool) -> list[dict]:
    """Every case to run, copied at start so editing a suite mid-batch changes nothing."""
    out = []
    for suite in suites:
        for case in sorted(suite.cases, key=lambda c: c.position):
            prompt = build_prompt(case.category, case.prompt, case.config)[0] if format_prompts else case.prompt
            out.append({"suite_id": suite.id, "case_id": case.id, "title": case.title or case.prompt[:80],
                        "category": case.category, "prompt": prompt, "expected": case.expected,
                        "config": dict(case.config or {})})
    return out


def _update(rt: HarnessRuntime, batch_id: int, **fields) -> None:
    with rt.sf() as session:
        row = session.get(HarnessSuiteBatch, batch_id)
        for k, v in fields.items():
            setattr(row, k, v)
        session.commit()


def _cancel_requested(rt: HarnessRuntime, batch_id: int) -> bool:
    with rt.sf() as session:
        return bool(session.get(HarnessSuiteBatch, batch_id).cancel_requested)


async def _invoke(rt: HarnessRuntime, agent_id: int, case: dict, mode: str, batch_id: int):
    for attempt in range(BUSY_RETRIES + 1):
        try:
            return await rt.invoke(agent_id, case["prompt"], reference=case["expected"], mode=mode,
                                   session_id=f"batch-{batch_id}-{uuid.uuid4().hex[:12]}")
        except InvokeRejected as exc:
            if exc.code != "concurrency_limit" or attempt == BUSY_RETRIES:
                raise
            await asyncio.sleep(BUSY_WAIT_S)
    raise AssertionError("unreachable")


async def run_batch(rt: HarnessRuntime, batch_id: int, agent_id: int, mode: str, cases: list[dict]) -> None:
    try:
        _update(rt, batch_id, status="running", total=len(cases))
        for done, case in enumerate(cases):
            while rt.is_measuring():  # never overlap a benchmark measurement
                await asyncio.sleep(POLL_S)
            if _cancel_requested(rt, batch_id):
                _update(rt, batch_id, status="cancelled", current_suite_id=None, finished_at=utcnow())
                return
            _update(rt, batch_id, current_suite_id=case["suite_id"])
            row = HarnessSuiteBatchCase(batch_id=batch_id, suite_id=case["suite_id"], case_id=case["case_id"],
                                        title=case["title"][:200], category=case["category"])
            try:
                result = await _invoke(rt, agent_id, case, mode, batch_id)
                row.status, row.run_id, row.turn_id = result.status, result.run_id, result.turn_id
                row.latency_ms = result.usage.get("duration_ms")
                row.error = result.error
                output = result.output
            except InvokeRejected as exc:
                row.status, row.error, output = "rejected", f"{exc.code}: {exc.message}", ""
            as_case = SimpleNamespace(category=case["category"], expected=case["expected"], config=case["config"])
            row.result, row.score, row.outcome = score_case(as_case, output, row.status)
            with rt.sf() as session:
                session.add(row)
                session.get(HarnessSuiteBatch, batch_id).completed = done + 1
                session.commit()
        _update(rt, batch_id, status="done", current_suite_id=None, finished_at=utcnow())
    except asyncio.CancelledError:
        _update(rt, batch_id, status="interrupted", error="the server stopped before the batch finished",
                finished_at=utcnow())
        raise
    except Exception as exc:  # noqa: BLE001 - a batch failure is recorded, never a crash
        log.exception("suite batch %s failed", batch_id)
        _update(rt, batch_id, status="error", error=str(exc), finished_at=utcnow())


def mark_interrupted(session: Session) -> int:
    """At startup: a batch still pending or running was cut off by the last shutdown."""
    rows = list(session.scalars(select(HarnessSuiteBatch).where(HarnessSuiteBatch.status.in_(ACTIVE))))
    for row in rows:
        row.status, row.finished_at = "interrupted", utcnow()
        row.error = row.error or "the server stopped before the batch finished"
    return len(rows)


# ------------------------------------------------------------------ views
def _summary(cases: list[HarnessSuiteBatchCase]) -> dict:
    scored = [c for c in cases if c.result in ("passed", "failed")]
    return {"run": len(cases), "passed": sum(c.result == "passed" for c in cases),
            "failed": sum(c.result == "failed" for c in cases),
            "unscored": sum(c.result == "unscored" for c in cases),
            "errors": sum(c.status != "ok" for c in cases),
            "accuracy": round(sum(c.result == "passed" for c in scored) / len(scored), 4) if scored else None}


def batch_out(session: Session, row: HarnessSuiteBatch, *, with_cases: bool = False) -> dict:
    names = {s.id: s.name for s in session.scalars(select(Suite).where(Suite.id.in_(row.suite_ids or [])))}
    sizes = dict(session.execute(select(TestCase.suite_id, func.count()).where(
        TestCase.suite_id.in_(row.suite_ids or [])).group_by(TestCase.suite_id)).all())
    suites = []
    for sid in row.suite_ids or []:
        mine = [c for c in row.cases if c.suite_id == sid]
        suites.append({"suite_id": sid, "name": names.get(sid, f"suite {sid} (deleted)"),
                       "cases": sizes.get(sid, 0), **_summary(mine)})
    out = {"id": row.id, "agent_id": row.agent_id, "mode": row.mode, "format_prompts": row.format_prompts,
           "status": row.status, "error": row.error, "total": row.total, "completed": row.completed,
           "current_suite_id": row.current_suite_id, "cancel_requested": row.cancel_requested,
           "suites": suites, "summary": _summary(list(row.cases)), "created_by": row.created_by,
           "created_at": iso_utc(row.created_at),
           "finished_at": iso_utc(row.finished_at)}
    if with_cases:
        out["cases"] = [{"id": c.id, "suite_id": c.suite_id, "case_id": c.case_id, "title": c.title,
                         "category": c.category, "run_id": c.run_id, "turn_id": c.turn_id, "status": c.status,
                         "result": c.result, "score": c.score, "outcome": c.outcome, "latency_ms": c.latency_ms,
                         "error": c.error} for c in row.cases]
    return out
