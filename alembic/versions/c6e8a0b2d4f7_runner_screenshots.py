"""Print de tela da máquina em tabela própria (escala do banco, passo 6)

Aditiva: tabela nova e isolada. As colunas antigas de `runners` (last_screenshot_image/_at) continuam como estão e
servem de reserva na leitura; o upload novo grava só na tabela nova. Idempotente.

Revision ID: c6e8a0b2d4f7
Revises: b5d7f9a1c3e5
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op


revision: str = "c6e8a0b2d4f7"
down_revision: str | Sequence[str] | None = "b5d7f9a1c3e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "IF OBJECT_ID('runner_screenshots', 'U') IS NULL "
        "CREATE TABLE runner_screenshots ("
        "runner_id INT NOT NULL CONSTRAINT pk_runner_screenshots PRIMARY KEY, "
        "image VARBINARY(MAX) NULL, "
        "digest NVARCHAR(32) NULL, "
        "captured_at DATETIMEOFFSET NOT NULL)"
    )


def downgrade() -> None:
    op.execute("IF OBJECT_ID('runner_screenshots', 'U') IS NOT NULL DROP TABLE runner_screenshots")
