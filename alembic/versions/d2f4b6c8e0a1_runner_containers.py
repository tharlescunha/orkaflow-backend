"""Containers de execucao informados pelo worker: runner_containers

Revision ID: d2f4b6c8e0a1
Revises: c1e3a5b7d9f2
Create Date: 2026-12-11 17:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d2f4b6c8e0a1"
down_revision: Union[str, Sequence[str], None] = "c1e3a5b7d9f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; sem worker em modo container ela fica vazia.
    op.create_table(
        "runner_containers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("runner_id", sa.Integer(), sa.ForeignKey("runners.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("image", sa.String(300), nullable=True),
        sa.Column("state", sa.String(12), nullable=False, server_default="running"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cpu_percent", sa.Float(), nullable=True),
        sa.Column("memory_mb", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("runner_id", "name", name="uq_runner_containers_runner_name"),
    )
    op.create_index("ix_runner_containers_runner_id", "runner_containers", ["runner_id"])
    op.create_index("ix_runner_containers_task_id", "runner_containers", ["task_id"])
    op.create_index("ix_runner_containers_state", "runner_containers", ["state"])


def downgrade() -> None:
    op.drop_index("ix_runner_containers_state", table_name="runner_containers")
    op.drop_index("ix_runner_containers_task_id", table_name="runner_containers")
    op.drop_index("ix_runner_containers_runner_id", table_name="runner_containers")
    op.drop_table("runner_containers")
