"""harness task catalog (add-harness-task-catalog, design.md D12)

Adds the versioned `harness_task_catalog` table and the run ledger's routing signal and routed intent/domain.
Purely additive; downgrade drops all of it.

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "harness_task_catalog",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.Column("updated_by", sa.String(200), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("name", "version", name="uq_harness_task_catalog_version"),
    )
    op.create_index("ix_harness_task_catalog_name", "harness_task_catalog", ["name"])
    with op.batch_alter_table("harness_run") as batch:
        batch.add_column(sa.Column("routing_signal", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("route_intent", sa.String(64), nullable=True))
        batch.add_column(sa.Column("route_domain", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("harness_run") as batch:
        batch.drop_column("route_domain")
        batch.drop_column("route_intent")
        batch.drop_column("routing_signal")
    op.drop_index("ix_harness_task_catalog_name", table_name="harness_task_catalog")
    op.drop_table("harness_task_catalog")
