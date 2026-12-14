"""classifier improvement loop (add-classifier-improvement-loop, design.md D5)

Adds the loop's configuration per router, uploaded labeller reports, one compared item per (run, dimension) with its
review, the fresh gold set, health reports and classifier releases. Downgrade drops them.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def _ts(name, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "harness_improvement_config",
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("schedule_days", sa.Integer(), nullable=False),
        sa.Column("audit_rate", sa.Float(), nullable=False),
        sa.Column("max_classification", sa.String(20), nullable=False),
        _ts("watermark_at", True),
        sa.Column("watermark_run_id", sa.String(32), nullable=True),
        _ts("last_report_at", True),
        sa.Column("updated_by", sa.String(200), nullable=False),
        _ts("updated_at"),
    )
    op.create_table(
        "harness_labeller_report",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("model", sa.String(300), nullable=False),
        sa.Column("taxonomy_hash", sa.String(100), nullable=False),
        sa.Column("gates", sa.JSON(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("uploaded_by", sa.String(200), nullable=False),
        _ts("created_at"),
    )
    op.create_index("ix_harness_labeller_report_model", "harness_labeller_report", ["model"])
    op.create_table(
        "harness_label_item",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.String(32), sa.ForeignKey("harness_run.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dimension", sa.String(20), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("queue_reason", sa.String(20), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("classifier_value", sa.String(100), nullable=False),
        sa.Column("classifier_confidence", sa.Float(), nullable=True),
        sa.Column("classifier_confident", sa.Boolean(), nullable=False),
        sa.Column("labeller_value", sa.String(100), nullable=False),
        sa.Column("labeller_confidence", sa.Float(), nullable=True),
        sa.Column("catalog_version", sa.Integer(), nullable=True),
        sa.Column("final_value", sa.String(100), nullable=True),
        sa.Column("destination", sa.String(10), nullable=True),
        sa.Column("resolved_by", sa.String(200), nullable=True),
        _ts("resolved_at", True),
        _ts("created_at"),
        sa.UniqueConstraint("run_id", "dimension", name="uq_label_item_run_dimension"),
    )
    op.create_index("ix_label_item_agent_status", "harness_label_item", ["agent_id", "status"])
    op.create_table(
        "harness_gold_turn",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.String(32), sa.ForeignKey("harness_run.id", ondelete="CASCADE"), nullable=False,
                  unique=True),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("catalog_version", sa.Integer(), nullable=True),
        sa.Column("added_by", sa.String(200), nullable=False),
        _ts("created_at"),
    )
    op.create_index("ix_harness_gold_turn_agent_id", "harness_gold_turn", ["agent_id"])
    op.create_table(
        "harness_classifier_report",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        _ts("window_start", True),
        _ts("window_end"),
        sa.Column("trigger", sa.String(20), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("findings", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=False),
        _ts("created_at"),
    )
    op.create_index("ix_harness_classifier_report_agent_id", "harness_classifier_report", ["agent_id"])
    op.create_table(
        "harness_classifier_release",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(200), nullable=False),
        sa.Column("candidate_provider", sa.String(200), nullable=False),
        sa.Column("endpoint", sa.String(500), nullable=False),
        sa.Column("version", sa.String(100), nullable=True),
        _ts("training_cutoff"),
        sa.Column("frozen_gold", sa.JSON(), nullable=True),
        sa.Column("evaluation", sa.JSON(), nullable=False),
        sa.Column("gates", sa.JSON(), nullable=False),
        sa.Column("recommended", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("previous_release_id", sa.Integer(), nullable=True),
        sa.Column("previous_base_url", sa.String(500), nullable=True),
        sa.Column("previous_thresholds", sa.JSON(), nullable=True),
        sa.Column("catalog_version", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(200), nullable=False),
        _ts("created_at"),
        sa.Column("promoted_by", sa.String(200), nullable=True),
        _ts("promoted_at", True),
    )
    op.create_index("ix_harness_classifier_release_agent_id", "harness_classifier_release", ["agent_id"])


def downgrade() -> None:
    for table in ("harness_classifier_release", "harness_classifier_report", "harness_gold_turn", "harness_label_item",
                  "harness_labeller_report", "harness_improvement_config"):
        op.drop_table(table)
