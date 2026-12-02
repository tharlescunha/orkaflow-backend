"""Task de teste/desenvolvimento (is_test): fica fora do dashboard, dos alertas e das estatísticas de erro

Revision ID: d3f5a7b9c1e2
Revises: c0d2e4f6a8b1
Create Date: 2026-12-01 14:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d3f5a7b9c1e2"
down_revision: Union[str, Sequence[str], None] = "c0d2e4f6a8b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Coluna com padrão falso: todas as tasks existentes continuam contando como hoje; o código antigo ignora a coluna.
    with op.batch_alter_table("tasks") as batch:
        batch.add_column(sa.Column("is_test", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch:
        batch.drop_column("is_test")
