"""Gatilhos de entrada (P5): tabela input_triggers

Revision ID: c8e0f2a4b6d8
Revises: b7d9f1a3c5e7
Create Date: 2026-12-08 09:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c8e0f2a4b6d8"
down_revision: Union[str, Sequence[str], None] = "b7d9f1a3c5e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; o código antigo nem a conhece.
    op.create_table(
        "input_triggers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("automation_id", sa.Integer(), sa.ForeignKey("automations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("mailbox", sa.String(200), nullable=True),
        sa.Column("sender_contains", sa.String(200), nullable=True),
        sa.Column("subject_contains", sa.String(200), nullable=True),
        sa.Column("site_id", sa.String(300), nullable=True),
        sa.Column("folder_path", sa.String(400), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("cursor_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("needs_task", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    )
    op.create_index("ix_input_triggers_automation_id", "input_triggers", ["automation_id"])
    op.create_index("ix_input_triggers_active", "input_triggers", ["active"])


def downgrade() -> None:
    op.drop_index("ix_input_triggers_active", table_name="input_triggers")
    op.drop_index("ix_input_triggers_automation_id", table_name="input_triggers")
    op.drop_table("input_triggers")
