"""Test grants (openspec change `add-external-agent-policy-specs`, design.md D4).

A Test console run of an external agent gets a grant issued by the platform: a random token, stored hashed, bound to
one agent and - for a staged run - one revision, expiring with the spawn (or at its timeout) and revoked when the
spawn returns. The spawned script receives it as `EVAL_TEST_GRANT`; the SDK sends it as `x-eval-test-grant` on its
gateway, tool, route and ingest calls.

Only a valid grant selects the staged revision, so an agent can never choose a staged (possibly looser) spec by
itself. A grant with no revision is the live-mode marker: it only marks the turn as test traffic. A grant that fails
its check is reported as `rejected` and the call is decided under the active revision - a grant is never an error.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, ControlTestGrant, utcnow

HEADER = "x-eval-test-grant"
ENV = "EVAL_TEST_GRANT"


@dataclass(frozen=True)
class GrantCheck:
    valid: bool
    revision_id: int | None = None
    reason: str | None = None
    grant_id: int | None = None  # the valid grant's id (add-external-test-run-ledger: links a turn to its run)
    traffic: str = "test"  # test | live: what a turn reported under this grant is recorded as


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def issue(session: Session, agent: Agent, *, revision_id: int | None, ttl_s: float, actor: str,
          test_run_id: str | None = None, traffic: str = "test") -> tuple[str, int]:
    """A new grant for `agent` (and `revision_id`, None for a live-mode marker): `(raw token, grant id)`. The raw token
    is returned only here. `test_run_id`: the external test run it is issued for (add-external-test-run-ledger).
    `traffic="live"` (a live-revision run with no instructions override, D9) links the run's turns without making
    them test traffic; it never selects a staged revision."""
    if traffic not in ("test", "live") or (traffic == "live" and revision_id is not None):
        raise ValueError("a live grant is for the active revision only")
    token = secrets.token_urlsafe(32)
    row = ControlTestGrant(agent_id=agent.id, token_hash=_hash(token), revision_id=revision_id, created_by=actor,
                           created_at=utcnow(), expires_at=utcnow() + timedelta(seconds=ttl_s),
                           test_run_id=test_run_id, traffic=traffic)
    session.add(row)
    session.flush()
    return token, row.id


def revoke(session: Session, grant_id: int) -> None:
    row = session.get(ControlTestGrant, grant_id)
    if row is not None and row.revoked_at is None:
        row.revoked_at = utcnow()
        session.flush()


def revoke_run(session: Session, run_id: str) -> int:
    """Revokes every still-open grant of one test run (its own and its hand-off children's); how many were open."""
    rows = session.scalars(select(ControlTestGrant).where(ControlTestGrant.test_run_id == run_id,
                                                          ControlTestGrant.revoked_at.is_(None))).all()
    now = utcnow()
    for row in rows:
        row.revoked_at = now
    session.flush()
    return len(rows)


def check(session: Session, agent: Agent, token: str | None) -> GrantCheck | None:
    """None when no token was presented; otherwise whether it is a live grant for `agent`."""
    if not token:
        return None
    row = session.scalar(select(ControlTestGrant).where(ControlTestGrant.token_hash == _hash(token)))
    if row is None:
        return GrantCheck(False, reason="unknown")
    if row.agent_id != agent.id:
        return GrantCheck(False, reason="other_agent")
    if row.revoked_at is not None:
        return GrantCheck(False, reason="revoked")
    if _aware(row.expires_at) <= _aware(utcnow()):
        return GrantCheck(False, reason="expired")
    return GrantCheck(True, revision_id=row.revision_id, grant_id=row.id, traffic=row.traffic or "test")
