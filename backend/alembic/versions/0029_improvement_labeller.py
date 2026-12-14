"""the router's evaluator as the improvement loop's labeller (add-classifier-improvement-loop, design.md D3, D5, D13)

Adds the loop's chosen labeller to its configuration and one stored label per labelled run. Downgrade drops both.

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("harness_improvement_config", sa.Column("labeller", sa.String(300), nullable=True))
    op.create_table(
        "harness_run_label",
        sa.Column("run_id", sa.String(32), sa.ForeignKey("harness_run.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model", sa.String(300), nullable=False),
        sa.Column("label", sa.JSON(), nullable=False),
        sa.Column("off_catalog", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_harness_run_label_agent_id", "harness_run_label", ["agent_id"])


def downgrade() -> None:
    op.drop_table("harness_run_label")
    op.drop_column("harness_improvement_config", "labeller")
