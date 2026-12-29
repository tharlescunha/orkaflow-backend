"""Notas dos recursos do Azure (tela Azure > Serviços)

Aditiva: tabela nova e isolada, nada existente é alterado. Idempotente.

Revision ID: d7f9b1c3e5a8
Revises: c6e8a0b2d4f7
Create Date: 2026-12-29
"""

from collections.abc import Sequence

from alembic import op


revision: str = "d7f9b1c3e5a8"
down_revision: str | Sequence[str] | None = "c6e8a0b2d4f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "IF OBJECT_ID('azure_resource_notes', 'U') IS NULL "
        "CREATE TABLE azure_resource_notes ("
        "id INT IDENTITY(1,1) NOT NULL CONSTRAINT pk_azure_resource_notes PRIMARY KEY, "
        "resource_id NVARCHAR(500) NOT NULL CONSTRAINT uq_azure_resource_notes_resource_id UNIQUE, "
        "description NVARCHAR(MAX) NULL, "
        "owner NVARCHAR(200) NULL, "
        "updated_by NVARCHAR(200) NULL, "
        "updated_at DATETIMEOFFSET NOT NULL)"
    )


def downgrade() -> None:
    op.execute("IF OBJECT_ID('azure_resource_notes', 'U') IS NOT NULL DROP TABLE azure_resource_notes")
