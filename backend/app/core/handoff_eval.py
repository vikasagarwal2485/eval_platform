"""add-human-handoff-ledger (design.md D8, spec `live-evaluation`): judging a turn's hand-off to a person.

`handoff_v1` is a second judge prompt in the live-evaluation worker. A turn with a hand-off gets a `target = handoff`
evaluation, queued once its answer evaluation finishes, with the same evaluators - so the same rules apply: no
self-judging, an evaluator the turn's classification does not allow is skipped, and every call goes through the
gateway. It is stored and shown apart from the answer's score and never changes it.

The judges see a redacted view only: the conversation (every personal-data type redacted), the destination's
description, the decision, and the agent's reason and summary. When names or addresses cannot be detected, the
hand-off is not judged at all (`pii_detection_failed`) rather than risk sending one.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.core.scoring.judge import JudgeCall
from app.models import AgentTurn, HumanHandoff, TurnEvaluation

PROMPT_VERSION = "handoff_v1"
ESCALATION = "Escalation appropriate"
CONTEXT = "Context sufficient"
RUBRIC = [
    {"name": ESCALATION, "description": "Given the conversation, it should have gone to a person, and to this "
                                        "destination rather than another or none"},
    {"name": CONTEXT, "description": "The handover reason and summary let a person act without asking the customer "
                                     "again for anything the conversation already told the agent"},
]
SYSTEM_PROMPT = (
    "You are a strict, impartial reviewer of a customer-facing agent's decision to hand a conversation to a person. "
    "Score the HAND-OFF against each criterion using an integer from 1 (very poor) to 5 (excellent). Personal data "
    "has been replaced with placeholders such as [REDACTED_EMAIL]; that is expected and is not a fault of the "
    "agent. Reply with JSON only."
)


class Unjudgeable(Exception):
    """The hand-off cannot be shown to a judge (its redaction could not run)."""


def latest_handoff(session: Session, turn: AgentTurn) -> HumanHandoff | None:
    return session.scalar(select(HumanHandoff).where(
        HumanHandoff.agent_id == turn.agent_id, HumanHandoff.turn_external_id == turn.external_id)
        .order_by(HumanHandoff.created_at.desc()).limit(1))


def maybe_queue(session: Session, answer: TurnEvaluation) -> TurnEvaluation | None:
    """After a turn's answer evaluation finishes: queues its hand-off evaluation (same evaluators), when the turn
    has a hand-off and no hand-off evaluation is already waiting."""
    if answer.target != "answer":
        return None
    turn = answer.turn
    if latest_handoff(session, turn) is None:
        return None
    waiting = session.scalar(select(TurnEvaluation.id).where(
        TurnEvaluation.turn_id == turn.id, TurnEvaluation.target == "handoff",
        TurnEvaluation.status.in_(("pending", "running"))).limit(1))
    if waiting is not None:
        return None
    return repo.create_pending_evaluation(session, turn, rubric=RUBRIC, evaluators=list(answer.evaluators or []),
                                          target="handoff")


def _redact(text: str) -> str:
    """Every personal-data type redacted, strictly: no fallback when names or addresses cannot be detected."""
    from app.control.handoff import ALL_PII_TYPES
    from app.harness.policies.builtin import find_pii
    from app.harness.policies.entities import DetectionFailed

    try:
        return find_pii(text or "", list(ALL_PII_TYPES))[0]
    except DetectionFailed as exc:
        raise Unjudgeable(f"personal data could not be redacted: {exc}") from exc


def build_call(session: Session, turn: AgentTurn, prior: list[AgentTurn], *, context_turns: int) -> JudgeCall:
    """The `handoff_v1` judge call for `turn`'s latest hand-off. Context sufficiency is not applicable to a denied
    hand-off (nothing reached a person), so only escalation is scored then."""
    from app.core.eval_context import build_context, turn_response_text
    from app.harness.org_policy import current_baseline

    h = latest_handoff(session, turn)
    if h is None:
        raise Unjudgeable("the turn has no hand-off")
    dest = current_baseline(session).destination(h.destination)
    description = (dest.description if dest is not None and dest.description else "(no description)")
    conversation = _redact(build_context(turn, prior, context_turns=context_turns)
                           + f"\n\nAGENT REPLY TO THE CUSTOMER:\n{turn_response_text(turn)}")
    denied = h.decision == "deny"
    task = (f"CONVERSATION (redacted):\n{conversation}\n\n"
            f"DESTINATION: {h.destination} ({h.channel or 'unknown channel'}) - {description}")
    response = (f"The agent handed this conversation to the destination above.\n"
                f"PLATFORM DECISION: {h.decision}" + (f" ({h.code})" if h.code else "") + "\n"
                f"REASON GIVEN BY THE AGENT: {_redact(h.reason or '')}\n"
                f"HANDOVER SUMMARY: {_redact(h.summary or '') or '(none)'}")
    if denied:
        response += "\n(The hand-off was refused by the platform, so no person received it.)"
    rubric = [c for c in RUBRIC if not (denied and c["name"] == CONTEXT)]
    extra = {"prompt": PROMPT_VERSION, "handoff_id": h.id, "handoff_decision": h.decision}
    if denied:
        extra["not_applicable"] = [CONTEXT]
    return JudgeCall(task=task, response=response, rubric=rubric, kind="handoff_eval", extra=extra,
                     system=SYSTEM_PROMPT, labels=("SITUATION", "HAND-OFF"))
