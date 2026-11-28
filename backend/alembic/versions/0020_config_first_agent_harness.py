"""config-first agent harness (add-config-first-agent-harness, design.md D15)

Adds `agent.runtime` (default `external`, so every existing agent reads back exactly as before) and
`agent.active_revision_id`, plus the harness tables: spec revisions, connectors, the org baseline, the run ledger
and the append-only audit log. Purely additive; downgrade drops all of it.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent") as batch:
        batch.add_column(sa.Column("runtime", sa.String(10), nullable=False, server_default="external"))
        batch.add_column(sa.Column("active_revision_id", sa.Integer(), nullable=True))

    op.create_table(
        "agent_spec_revision",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("spec_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("gate_result", sa.JSON(), nullable=True),
        sa.Column("staged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("agent_id", "number", name="uq_agent_spec_revision_number"),
    )
    op.create_index("ix_agent_spec_revision_agent_id", "agent_spec_revision", ["agent_id"])
    op.create_index("ix_agent_spec_revision_spec_hash", "agent_spec_revision", ["spec_hash"])

    op.create_table(
        "harness_connector",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("transport", sa.String(20), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("tools", sa.JSON(), nullable=False),
        sa.Column("credential_env", sa.JSON(), nullable=False),
        sa.Column("timeout_s", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "harness_org_policy",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("policy", sa.JSON(), nullable=False),
        sa.Column("policy_hash", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(200), nullable=False),
    )

    op.create_table(
        "harness_run",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "revision_id", sa.Integer(), sa.ForeignKey("agent_spec_revision.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("revision_number", sa.Integer(), nullable=True),
        sa.Column("spec_hash", sa.String(64), nullable=False),
        sa.Column("traffic", sa.String(10), nullable=False),
        sa.Column("turn_external_id", sa.String(200), nullable=False),
        sa.Column("session_external_id", sa.String(200), nullable=False),
        sa.Column(
            "parent_run_id", sa.String(32), sa.ForeignKey("harness_run.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("input", sa.Text(), nullable=False),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("output", sa.Text(), nullable=False),
        sa.Column("decisions", sa.JSON(), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("spans", sa.JSON(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_harness_run_agent_id", "harness_run", ["agent_id"])
    op.create_index("ix_harness_run_turn_external_id", "harness_run", ["turn_external_id"])
    op.create_index("ix_harness_run_parent_run_id", "harness_run", ["parent_run_id"])
    op.create_index("ix_harness_run_agent_started", "harness_run", ["agent_id", "started_at"])

    op.create_table(
        "harness_audit_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(200), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("target_type", sa.String(30), nullable=False),
        sa.Column("target_id", sa.String(200), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    op.create_index("ix_harness_audit_event_ts", "harness_audit_event", ["ts"])
    op.create_index("ix_harness_audit_target", "harness_audit_event", ["target_type", "target_id"])


def downgrade() -> None:
    op.drop_index("ix_harness_audit_target", table_name="harness_audit_event")
    op.drop_index("ix_harness_audit_event_ts", table_name="harness_audit_event")
    op.drop_table("harness_audit_event")
    op.drop_index("ix_harness_run_agent_started", table_name="harness_run")
    op.drop_index("ix_harness_run_parent_run_id", table_name="harness_run")
    op.drop_index("ix_harness_run_turn_external_id", table_name="harness_run")
    op.drop_index("ix_harness_run_agent_id", table_name="harness_run")
    op.drop_table("harness_run")
    op.drop_table("harness_org_policy")
    op.drop_table("harness_connector")
    op.drop_index("ix_agent_spec_revision_spec_hash", table_name="agent_spec_revision")
    op.drop_index("ix_agent_spec_revision_agent_id", table_name="agent_spec_revision")
    op.drop_table("agent_spec_revision")
    with op.batch_alter_table("agent") as batch:
        batch.drop_column("active_revision_id")
        batch.drop_column("runtime")
