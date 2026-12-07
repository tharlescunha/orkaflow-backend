"""Rotação do token da máquina (S10): tabela runner_token_states

Revision ID: b7d9f1a3c5e7
Revises: a6c8e0f2b4d6
Create Date: 2026-12-07 21:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7d9f1a3c5e7"
down_revision: Union[str, Sequence[str], None] = "a6c8e0f2b4d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: `runners` não muda; o código antigo nem a conhece.
    op.create_table(
        "runner_token_states",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("runner_id", sa.Integer(), sa.ForeignKey("runners.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_token_hash", sa.String(255), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    )
    op.create_index("ix_runner_token_states_runner_id", "runner_token_states", ["runner_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_runner_token_states_runner_id", table_name="runner_token_states")
    op.drop_table("runner_token_states")
