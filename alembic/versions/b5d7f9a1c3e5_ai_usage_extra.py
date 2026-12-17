"""telemetria: coluna `extra` (JSON) com todos os campos que a maquina envia, sem texto de conteudo

Aditiva: so acrescenta uma coluna nula em quatro tabelas ai_usage_* (idempotente). Linhas antigas ficam com NULL.
Eventos (ai_usage_events) ja tem `attrs` e nao muda.

Revision ID: b5d7f9a1c3e5
Revises: a4c8e1f3b7d9
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op


revision: str = "b5d7f9a1c3e5"
down_revision: str | Sequence[str] | None = "a4c8e1f3b7d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("ai_usage_calls", "ai_usage_tool_calls", "ai_usage_sessions", "ai_usage_metrics")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"IF COL_LENGTH('{table}', 'extra') IS NULL ALTER TABLE {table} ADD extra NVARCHAR(MAX) NULL")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"IF COL_LENGTH('{table}', 'extra') IS NOT NULL ALTER TABLE {table} DROP COLUMN extra")
