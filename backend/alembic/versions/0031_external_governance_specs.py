"""external governance specs: versioned governance for external agents, test grants and test traffic

Schema (openspec change `add-external-agent-policy-specs`):
- `agent.staged_policy_fallbacks` - the staged revision's differing policy fallbacks (candidate gateway groups);
- `agent_turn.traffic` / `governance_revision` - test traffic and the revision an external turn ran under;
- `control_decision.governance_revision` / `test_grant` - the revision a decision was made under, and the grant;
- `control_turn_usage.tool_calls` - the per-turn tool-call budget;
- `control_test_grant` - platform-issued, hashed, short-lived Test console grants.

Data (design.md D10): every external agent gets an active governance revision 1 built from its four governance
columns, with no agent policies and no budgets, so no decision changes; one audit event per agent. Downgrade drops
the revisions this migration created and the schema; the agent columns are untouched, so nothing is lost.

Revision ID: 0031
Revises: 0030
"""

import hashlib
import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

MIGRATION_ACTOR = "migration"


def _spec(row) -> dict:
    def load(v, default):
        if v is None:
            return default
        return json.loads(v) if isinstance(v, str) else v

    return {
        "apiVersion": "harness/v1", "kind": "ExternalGovernanceSpec",
        "data_classification": row.data_classification or "internal",
        "enforcement_mode": row.enforcement_mode or "enforce",
        "policy_fallbacks": dict(load(row.policy_fallbacks, {}) or {}),
        "connectors": list(load(row.connector_allowlist, []) or []),
        "policies": [], "budgets": {},
    }


def _hash(doc: dict) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def upgrade() -> None:
    with op.batch_alter_table("agent") as b:
        b.add_column(sa.Column("staged_policy_fallbacks", sa.JSON(), nullable=True))
    with op.batch_alter_table("agent_turn") as b:
        b.add_column(sa.Column("traffic", sa.String(10), nullable=False, server_default="live"))
        b.add_column(sa.Column("governance_revision", sa.Integer(), nullable=True))
    with op.batch_alter_table("control_decision") as b:
        b.add_column(sa.Column("governance_revision", sa.Integer(), nullable=True))
        b.add_column(sa.Column("test_grant", sa.String(10), nullable=True))
    with op.batch_alter_table("control_turn_usage") as b:
        b.add_column(sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "control_test_grant",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("revision_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_control_test_grant_agent_id", "control_test_grant", ["agent_id"])

    conn = op.get_bind()
    now = datetime.now(UTC)
    agents = conn.execute(sa.text(
        "SELECT id, name, data_classification, enforcement_mode, policy_fallbacks, connector_allowlist FROM agent "
        "WHERE COALESCE(runtime, 'external') != 'hosted'")).fetchall()
    for row in agents:
        has = conn.execute(sa.text("SELECT 1 FROM agent_spec_revision WHERE agent_id = :a LIMIT 1"),
                           {"a": row.id}).first()
        if has is not None:
            continue
        doc = _spec(row)
        spec_hash = _hash(doc)
        conn.execute(sa.text(
            "INSERT INTO agent_spec_revision (agent_id, number, spec, spec_hash, status, created_at, created_by, note, "
            "activated_at) VALUES (:a, 1, :spec, :hash, 'active', :now, :actor, :note, :now)"),
            {"a": row.id, "spec": json.dumps(doc), "hash": spec_hash, "now": now, "actor": MIGRATION_ACTOR,
             "note": "governance settings at the introduction of governance specs"})
        rev_id = conn.execute(sa.text("SELECT id FROM agent_spec_revision WHERE agent_id = :a AND number = 1"),
                              {"a": row.id}).scalar()
        conn.execute(sa.text("UPDATE agent SET active_revision_id = :r WHERE id = :a"), {"r": rev_id, "a": row.id})
        conn.execute(sa.text(
            "INSERT INTO harness_audit_event (ts, actor, action, target_type, target_id, details) "
            "VALUES (:now, :actor, 'revision.create', 'agent', :a, :details)"),
            {"now": now, "actor": MIGRATION_ACTOR, "a": str(row.id), "details": json.dumps(
                {"revision": 1, "spec_hash": spec_hash, "runtime": "external", "activated": True,
                 "note": "migration", "name": row.name})})


def downgrade() -> None:
    conn = op.get_bind()
    ids = [r.agent_id for r in conn.execute(sa.text(
        "SELECT agent_id FROM agent_spec_revision WHERE created_by = :actor AND number = 1"),
        {"actor": MIGRATION_ACTOR}).fetchall()]
    conn.execute(sa.text("DELETE FROM agent_spec_revision WHERE agent_id IN (SELECT id FROM agent WHERE "
                         "COALESCE(runtime, 'external') != 'hosted')"))
    for agent_id in ids:
        conn.execute(sa.text("UPDATE agent SET active_revision_id = NULL WHERE id = :a"), {"a": agent_id})
    op.drop_index("ix_control_test_grant_agent_id", table_name="control_test_grant")
    op.drop_table("control_test_grant")
    with op.batch_alter_table("control_turn_usage") as b:
        b.drop_column("tool_calls")
    with op.batch_alter_table("control_decision") as b:
        b.drop_column("test_grant")
        b.drop_column("governance_revision")
    with op.batch_alter_table("agent_turn") as b:
        b.drop_column("governance_revision")
        b.drop_column("traffic")
    with op.batch_alter_table("agent") as b:
        b.drop_column("staged_policy_fallbacks")
