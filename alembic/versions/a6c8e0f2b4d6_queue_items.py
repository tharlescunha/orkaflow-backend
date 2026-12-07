"""Fila de entrada por automação (P6): tabela queue_items

Revision ID: a6c8e0f2b4d6
Revises: f5b7c9d1e3a4
Create Date: 2026-12-07 19:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a6c8e0f2b4d6"
down_revision: Union[str, Sequence[str], None] = "f5b7c9d1e3a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; o código antigo nem a conhece.
    op.create_table(
        "queue_items",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("automation_id", sa.Integer(), sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ref", sa.String(200), nullable=False),
        sa.Column("payload", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        # SET NULL (e não CASCADE) para o SQL Server não recusar caminhos de cascata múltiplos.
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    )
    op.create_index("ix_queue_items_automation_id", "queue_items", ["automation_id"])
    op.create_index("ix_queue_items_status", "queue_items", ["status"])
    op.create_index("ix_queue_items_task_id", "queue_items", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_queue_items_task_id", table_name="queue_items")
    op.drop_index("ix_queue_items_status", table_name="queue_items")
    op.drop_index("ix_queue_items_automation_id", table_name="queue_items")
    op.drop_table("queue_items")
