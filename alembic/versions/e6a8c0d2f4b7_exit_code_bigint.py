"""task_telemetries.exit_code em BIGINT (alinha o banco novo com a produção)

Revision ID: e6a8c0d2f4b7
Revises: d5f7b9c1e3a6
Create Date: 2026-12-10 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e6a8c0d2f4b7"
down_revision: Union[str, Sequence[str], None] = "d5f7b9c1e3a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Códigos de saída do Windows passam de 2^31 (ex.: 3221225786). Na produção a coluna já é
    # bigint; a migração original a criou como int. Só altera onde ainda for int (na produção é no-op).
    bind = op.get_bind()
    if bind.dialect.name != "mssql":
        return
    if op.get_context().as_sql:
        # Modo offline (gerar T-SQL): não dá para inspecionar o banco; ALTER para o mesmo tipo é inofensivo.
        needs_alter = True
    else:
        cols = {c["name"]: c["type"] for c in sa.inspect(bind).get_columns("task_telemetries")}
        needs_alter = "exit_code" in cols and not isinstance(cols["exit_code"], sa.BigInteger)
    if needs_alter:
        op.alter_column("task_telemetries", "exit_code", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=True)


def downgrade() -> None:
    # Não volta para int: valores acima de 2^31 já existem e a conversão falharia.
    pass
