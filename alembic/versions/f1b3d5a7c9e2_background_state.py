"""Estado operacional (ES1/ES2): background_heartbeats e background_leases

Revision ID: f1b3d5a7c9e2
Revises: e0a2c4e6f8b1
Create Date: 2026-12-09 09:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1b3d5a7c9e2"
down_revision: Union[str, Sequence[str], None] = "e0a2c4e6f8b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _stamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    ]


def upgrade() -> None:
    # Tabelas novas e isoladas: nada existente muda; o código antigo nem as conhece.
    op.create_table(
        "background_heartbeats",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("service", sa.String(60), nullable=False),
        sa.Column("host", sa.String(120), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("interval_seconds", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(500), nullable=True),
        *_stamps(),
    )
    op.create_index("ix_background_heartbeats_service", "background_heartbeats", ["service"], unique=True)
    op.create_table(
        "background_leases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("holder", sa.String(200), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        *_stamps(),
    )
    op.create_index("ix_background_leases_name", "background_leases", ["name"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_background_leases_name", table_name="background_leases")
    op.drop_table("background_leases")
    op.drop_index("ix_background_heartbeats_service", table_name="background_heartbeats")
    op.drop_table("background_heartbeats")
