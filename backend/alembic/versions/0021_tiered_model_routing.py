"""tiered model routing (add-tiered-model-routing, design.md D13)

Adds the run ledger's difficulty and tier choices, and the tier sweep and tier analysis tables. Purely additive;
downgrade drops all of it.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("harness_run") as batch:
        batch.add_column(sa.Column("difficulty", sa.Float(), nullable=True))
        batch.add_column(sa.Column("difficulty_source", sa.String(20), nullable=True))
        batch.add_column(sa.Column("tier_choices", sa.JSON(), nullable=True))

    op.create_table(
        "harness_tier_sweep",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("suite_id", sa.Integer(), sa.ForeignKey("suite.id", ondelete="SET NULL"), nullable=True),
        sa.Column("categories", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("budget_usd", sa.Float(), nullable=False),
        sa.Column("spent_usd", sa.Float(), nullable=False),
        sa.Column("estimate", sa.JSON(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_harness_tier_sweep_agent_id", "harness_tier_sweep", ["agent_id"])

    op.create_table(
        "harness_tier_sweep_case",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sweep_id", sa.Integer(), sa.ForeignKey("harness_tier_sweep.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_case.id", ondelete="SET NULL"), nullable=True),
        sa.Column("slot", sa.String(64), nullable=True),
        sa.Column("tier", sa.String(10), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("difficulty", sa.Float(), nullable=True),
        sa.Column("difficulty_source", sa.String(20), nullable=True),
    )
    op.create_index("ix_harness_tier_sweep_case_sweep_id", "harness_tier_sweep_case", ["sweep_id"])

    op.create_table(
        "harness_tier_analysis",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sweep_id", sa.Integer(), sa.ForeignKey("harness_tier_sweep.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_revision", sa.Integer(), nullable=False),
        sa.Column("objective", sa.JSON(), nullable=False),
        sa.Column("matrix", sa.JSON(), nullable=False),
        sa.Column("live", sa.JSON(), nullable=False),
        sa.Column("recommendations", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("applied_revision", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_harness_tier_analysis_agent_id", "harness_tier_analysis", ["agent_id"])


def downgrade() -> None:
    op.drop_index("ix_harness_tier_analysis_agent_id", table_name="harness_tier_analysis")
    op.drop_table("harness_tier_analysis")
    op.drop_index("ix_harness_tier_sweep_case_sweep_id", table_name="harness_tier_sweep_case")
    op.drop_table("harness_tier_sweep_case")
    op.drop_index("ix_harness_tier_sweep_agent_id", table_name="harness_tier_sweep")
    op.drop_table("harness_tier_sweep")
    with op.batch_alter_table("harness_run") as batch:
        batch.drop_column("tier_choices")
        batch.drop_column("difficulty_source")
        batch.drop_column("difficulty")
