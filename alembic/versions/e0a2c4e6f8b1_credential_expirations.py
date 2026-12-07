"""Vencimento de credencial (F2): tabela credential_expirations

Revision ID: e0a2c4e6f8b1
Revises: d9f1a3c5e7b9
Create Date: 2026-12-08 15:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e0a2c4e6f8b1"
down_revision: Union[str, Sequence[str], None] = "d9f1a3c5e7b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: `credentials` não muda; o código antigo nem a conhece.
    op.create_table(
        "credential_expirations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("credential_id", sa.Integer(), sa.ForeignKey("credentials.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_on", sa.Date(), nullable=False),
        sa.Column("warn_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("notified_stage", sa.String(10), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    )
    op.create_index("ix_credential_expirations_credential_id", "credential_expirations", ["credential_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_credential_expirations_credential_id", table_name="credential_expirations")
    op.drop_table("credential_expirations")
