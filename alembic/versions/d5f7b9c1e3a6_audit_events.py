"""Auditoria automática: tabela audit_events

Revision ID: d5f7b9c1e3a6
Revises: c4e6a8b0d2f5
Create Date: 2026-12-10 09:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d5f7b9c1e3a6"
down_revision: Union[str, Sequence[str], None] = "c4e6a8b0d2f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Tabela nova e isolada: nada existente muda; o código antigo nem a conhece.
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("user_login", sa.String(100), nullable=True),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("token_prefix", sa.String(20), nullable=True),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("path", sa.String(400), nullable=False),
        sa.Column("entity", sa.String(60), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("entity_label", sa.String(200), nullable=True),
        sa.Column("action", sa.String(60), nullable=True),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(200), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
    )
    # Índices pensados para os filtros da tela (ainda não publicados, então dá para ajustar aqui).
    op.create_index("ix_audit_events_created_at", "audit_events", ["created_at"])
    op.create_index("ix_audit_events_user_id_id", "audit_events", ["user_id", "id"])
    op.create_index("ix_audit_events_user_login", "audit_events", ["user_login"])  # filtro por prefixo do login
    op.create_index("ix_audit_events_entity_id_id", "audit_events", ["entity", "entity_id", "id"])


def downgrade() -> None:
    # ATENÇÃO: apagar a tabela apaga a trilha de auditoria. Para desfazer o efeito sem perder dados, use
    # AUDIT_EVENTS_ENABLED=false em vez de voltar esta migração.
    for name in ("entity_id_id", "user_login", "user_id_id", "created_at"):
        op.drop_index(f"ix_audit_events_{name}", table_name="audit_events")
    op.drop_table("audit_events")
