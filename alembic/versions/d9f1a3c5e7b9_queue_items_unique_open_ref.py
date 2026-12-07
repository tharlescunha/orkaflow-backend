"""Fila (P6): índice único filtrado para o mesmo ref aberto na mesma automação

Revision ID: d9f1a3c5e7b9
Revises: c8e0f2a4b6d8
Create Date: 2026-12-08 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9f1a3c5e7b9"
down_revision: Union[str, Sequence[str], None] = "c8e0f2a4b6d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX = "uq_queue_items_open_ref"


def upgrade() -> None:
    # Só índice (nenhuma coluna): duas corridas de enfileiramento não duplicam mais um item aberto.
    # Se já existirem duplicados abertos, resolve antes: apaga só o pendente repetido (o mais novo); item em andamento nunca é apagado.
    op.execute(
        sa.text(
            """
            DELETE q FROM queue_items q
            WHERE q.status = 'pending' AND EXISTS (
                SELECT 1 FROM queue_items o
                WHERE o.automation_id = q.automation_id AND o.ref = q.ref
                  AND o.status IN ('pending','processing') AND o.id < q.id
            )
            """
        )
    )
    op.create_index(
        INDEX,
        "queue_items",
        ["automation_id", "ref"],
        unique=True,
        mssql_where=sa.text("status IN ('pending','processing')"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="queue_items")
