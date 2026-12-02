"""shared control plane (add-shared-control-plane, design.md D5, D7, D9)

Adds the control decision ledger and the per-turn usage store, an external agent's governance settings (its data
classification, enforcement mode, policy fallbacks and connector allowlist) and a turn's governance. Existing external
agents become `internal` and `enforce` (the operator confirmed none is running). Downgrade drops all of it.

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "control_decision",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=True),
        sa.Column("runtime", sa.String(10), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("turn_external_id", sa.String(200), nullable=True),
        sa.Column("session_external_id", sa.String(200), nullable=True),
        sa.Column("group", sa.String(300), nullable=True),
        sa.Column("model", sa.String(300), nullable=True),
        sa.Column("provider", sa.String(200), nullable=True),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("would_decision", sa.String(20), nullable=True),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("code", sa.String(40), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("classification", sa.String(20), nullable=True),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("policies", sa.JSON(), nullable=False),
        sa.Column("baseline_version", sa.Integer(), nullable=True),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_control_decision_agent_ts", "control_decision", ["agent_id", "ts"])
    op.create_index("ix_control_decision_turn", "control_decision", ["agent_id", "turn_external_id"])
    op.create_table(
        "control_turn_usage",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("turn_external_id", sa.String(200), nullable=False),
        sa.Column("llm_calls", sa.Integer(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("agent_id", "turn_external_id", name="uq_control_turn_usage"),
    )
    with op.batch_alter_table("agent") as batch:
        batch.add_column(sa.Column("data_classification", sa.String(20), nullable=True))
        batch.add_column(sa.Column("enforcement_mode", sa.String(10), nullable=True))
        batch.add_column(sa.Column("policy_fallbacks", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
        batch.add_column(sa.Column("connector_allowlist", sa.JSON(), nullable=False,
                                   server_default=sa.text("'[]'")))
        batch.add_column(sa.Column("control_key_enc", sa.LargeBinary(), nullable=True))
    with op.batch_alter_table("agent_turn") as batch:
        batch.add_column(sa.Column("governance", sa.String(20), nullable=True))
        batch.add_column(sa.Column("governance_detail", sa.JSON(), nullable=True))
    op.execute("UPDATE agent SET data_classification = 'internal', enforcement_mode = 'enforce' "
               "WHERE runtime = 'external' OR runtime IS NULL")


def downgrade() -> None:
    with op.batch_alter_table("agent_turn") as batch:
        batch.drop_column("governance_detail")
        batch.drop_column("governance")
    with op.batch_alter_table("agent") as batch:
        batch.drop_column("control_key_enc")
        batch.drop_column("connector_allowlist")
        batch.drop_column("policy_fallbacks")
        batch.drop_column("enforcement_mode")
        batch.drop_column("data_classification")
    op.drop_table("control_turn_usage")
    op.drop_index("ix_control_decision_turn", table_name="control_decision")
    op.drop_index("ix_control_decision_agent_ts", table_name="control_decision")
    op.drop_table("control_decision")
