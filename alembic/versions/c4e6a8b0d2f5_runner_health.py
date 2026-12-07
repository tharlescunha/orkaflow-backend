"""Saúde da máquina (UX7): tabela runner_health_infos

Revision ID: c4e6a8b0d2f5
Revises: b3d5f7a9c1e4
Create Date: 2026-12-09 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4e6a8b0d2f5"
down_revision: Union[str, Sequence[str], None] = "b3d5f7a9c1e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "runner_health_infos",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("runner_id", sa.Integer(), sa.ForeignKey("runners.id", ondelete="CASCADE"), nullable=False),
        sa.Column("disk_free_gb", sa.Float(), nullable=True),
        sa.Column("disk_total_gb", sa.Float(), nullable=True),
        sa.Column("optional_flags", sa.String(300), nullable=True),
        sa.Column("worker_started_at", sa.String(40), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("runner_id", name="uq_runner_health_infos_runner"),
    )
    op.create_index("ix_runner_health_infos_runner_id", "runner_health_infos", ["runner_id"])


def downgrade() -> None:
    op.drop_index("ix_runner_health_infos_runner_id", table_name="runner_health_infos")
    op.drop_table("runner_health_infos")
