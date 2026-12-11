"""Pool de credenciais por sistema: credential_pools, credential_pool_members, credential_leases

Revision ID: c1e3a5b7d9f2
Revises: b9d1f3a5c7e8
Create Date: 2026-12-11 15:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1e3a5b7d9f2"
down_revision: Union[str, Sequence[str], None] = "b9d1f3a5c7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _stamps():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    ]


def upgrade() -> None:
    # Tabelas novas e isoladas: nada existente muda; o código antigo nem as conhece (flag CREDENTIAL_POOL_ENABLED desligada).
    op.create_table(
        "credential_pools",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("system", sa.String(100), nullable=False),
        sa.Column("repository_id", sa.Integer(), sa.ForeignKey("repositories.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("lease_ttl_seconds", sa.Integer(), nullable=False, server_default="1800"),
        sa.Column("release_grace_seconds", sa.Integer(), nullable=False, server_default="120"),
        *_stamps(),
        sa.UniqueConstraint("name", name="uq_credential_pools_name"),
    )
    op.create_index("ix_credential_pools_system", "credential_pools", ["system"])
    op.create_index("ix_credential_pools_repository_id", "credential_pools", ["repository_id"])

    op.create_table(
        "credential_pool_members",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("pool_id", sa.Integer(), sa.ForeignKey("credential_pools.id", ondelete="CASCADE"), nullable=False),
        sa.Column("credential_id", sa.Integer(), sa.ForeignKey("credentials.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        *_stamps(),
        sa.UniqueConstraint("pool_id", "credential_id", name="uq_credential_pool_members_pool_credential"),
    )
    op.create_index("ix_credential_pool_members_pool_id", "credential_pool_members", ["pool_id"])
    op.create_index("ix_credential_pool_members_credential_id", "credential_pool_members", ["credential_id"])

    op.create_table(
        "credential_leases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("credential_id", sa.Integer(), sa.ForeignKey("credentials.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("state", sa.String(12), nullable=False, server_default="free"),
        sa.Column("pool_id", sa.Integer(), nullable=True),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("runner_id", sa.Integer(), nullable=True),
        sa.Column("holder", sa.String(200), nullable=True),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_deadline_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.UniqueConstraint("credential_id", name="uq_credential_leases_credential_id"),
    )
    op.create_index("ix_credential_leases_state", "credential_leases", ["state"])
    op.create_index("ix_credential_leases_pool_id", "credential_leases", ["pool_id"])
    op.create_index("ix_credential_leases_task_id", "credential_leases", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_credential_leases_task_id", table_name="credential_leases")
    op.drop_index("ix_credential_leases_pool_id", table_name="credential_leases")
    op.drop_index("ix_credential_leases_state", table_name="credential_leases")
    op.drop_table("credential_leases")
    op.drop_index("ix_credential_pool_members_credential_id", table_name="credential_pool_members")
    op.drop_index("ix_credential_pool_members_pool_id", table_name="credential_pool_members")
    op.drop_table("credential_pool_members")
    op.drop_index("ix_credential_pools_repository_id", table_name="credential_pools")
    op.drop_index("ix_credential_pools_system", table_name="credential_pools")
    op.drop_table("credential_pools")
