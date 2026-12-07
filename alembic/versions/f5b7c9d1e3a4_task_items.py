"""Itens por execução (P1): tabela task_items

Revision ID: f5b7c9d1e3a4
Revises: e4a6b8c0d2f3
Create Date: 2026-12-07 17:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f5b7c9d1e3a4"
down_revision: Union[str, Sequence[str], None] = "e4a6b8c0d2f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; o código antigo nem a conhece.
    op.create_table(
        "task_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ref", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("message", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    )
    op.create_index("ix_task_items_task_id", "task_items", ["task_id"])
    op.create_index("ix_task_items_status", "task_items", ["status"])


def downgrade() -> None:
    op.drop_index("ix_task_items_status", table_name="task_items")
    op.drop_index("ix_task_items_task_id", table_name="task_items")
    op.drop_table("task_items")
