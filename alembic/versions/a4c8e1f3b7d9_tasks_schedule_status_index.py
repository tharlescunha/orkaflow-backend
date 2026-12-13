"""indice tasks (schedule_id, status, id) para o alerta de falhas seguidas

A consulta failing_streak (notification_service) roda ~40 mil vezes por dia e le
~650 paginas por execucao: filtra por schedule_id + status e ordena por id desc.
Este indice deixa a consulta ser resolvida por busca direta.

Aditiva: so cria um indice (idempotente). Nao muda dados nem codigo.

Revision ID: a4c8e1f3b7d9
Revises: e3a5c7e9f1b3
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op


revision: str = "a4c8e1f3b7d9"
down_revision: str | Sequence[str] | None = "e3a5c7e9f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_tasks_schedule_status_id"


def upgrade() -> None:
    op.execute(
        f"""
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes
            WHERE name = '{INDEX}' AND object_id = OBJECT_ID('tasks')
        )
        BEGIN
            CREATE INDEX {INDEX}
            ON tasks (schedule_id, status, id)
            INCLUDE (finished_at, last_update_at, created_at)
            WITH (ONLINE = ON);
        END
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        IF EXISTS (
            SELECT 1 FROM sys.indexes
            WHERE name = '{INDEX}' AND object_id = OBJECT_ID('tasks')
        )
        BEGIN
            DROP INDEX {INDEX} ON tasks;
        END
        """
    )
