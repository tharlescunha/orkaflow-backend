"""Proteções automáticas (AU3/AU4): tabela auto_protections

Revision ID: a2c4e6f8b0d3
Revises: f1b3d5a7c9e2
Create Date: 2026-12-09 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a2c4e6f8b0d3"
down_revision: Union[str, Sequence[str], None] = "f1b3d5a7c9e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; o código antigo nem a conhece.
    op.create_table(
        "auto_protections",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(10), nullable=False, server_default="open"),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("kind", "target_id", name="uq_auto_protections_kind_target"),
    )
    op.create_index("ix_auto_protections_kind", "auto_protections", ["kind"])


def downgrade() -> None:
    op.drop_index("ix_auto_protections_kind", table_name="auto_protections")
    op.drop_table("auto_protections")
