"""Escopo de tokens de integração (SG1): tabela api_token_scopes

Revision ID: b3d5f7a9c1e4
Revises: a2c4e6f8b0d3
Create Date: 2026-12-09 11:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b3d5f7a9c1e4"
down_revision: Union[str, Sequence[str], None] = "a2c4e6f8b0d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova; os tokens que já existem continuam com acesso completo (sem linha).
    op.create_table(
        "api_token_scopes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("token_id", sa.Integer(), sa.ForeignKey("api_tokens.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("token_id", name="uq_api_token_scopes_token"),
    )
    op.create_index("ix_api_token_scopes_token_id", "api_token_scopes", ["token_id"])


def downgrade() -> None:
    op.drop_index("ix_api_token_scopes_token_id", table_name="api_token_scopes")
    op.drop_table("api_token_scopes")
