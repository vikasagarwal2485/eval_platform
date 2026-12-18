"""Rename the external agent spec kind: ExternalGovernanceSpec -> ExternalAgentSpec

Data only. The external agent's spec is shown as its Harness, like a hosted agent's, so its kind is renamed to match.
Every stored revision with the old kind is rewritten under the new one, and its `spec_hash` recomputed from the
rewritten document (the hash covers the whole normalized spec, kind included). The audit trail keeps the hashes it
recorded at the time. The application still reads a document written with the old kind.

Revision ID: 0034
Revises: 0033
"""

import hashlib
import json

import sqlalchemy as sa

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

OLD, NEW = "ExternalGovernanceSpec", "ExternalAgentSpec"


def _hash(doc: dict) -> str:
    # the same canonical form as app.harness.hashing.content_hash
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def _rename(src: str, dst: str) -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, spec FROM agent_spec_revision")).fetchall()
    for row in rows:
        spec = json.loads(row.spec) if isinstance(row.spec, str) else dict(row.spec or {})
        if spec.get("kind") != src:
            continue
        spec["kind"] = dst
        conn.execute(sa.text("UPDATE agent_spec_revision SET spec = :spec, spec_hash = :hash WHERE id = :id"),
                     {"spec": json.dumps(spec), "hash": _hash(spec), "id": row.id})


def upgrade() -> None:
    _rename(OLD, NEW)


def downgrade() -> None:
    _rename(NEW, OLD)
