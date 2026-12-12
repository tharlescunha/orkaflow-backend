"""Tela por container e imagens prontas: runner_container_frames, runner_container_images

Revision ID: e3a5c7e9f1b3
Revises: d2f4b6c8e0a1
Create Date: 2026-12-11 21:30:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3a5c7e9f1b3"
down_revision: Union[str, Sequence[str], None] = "d2f4b6c8e0a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Duas tabelas novas e isoladas: nada existente muda; sem worker em modo container elas ficam vazias.
    op.create_table(
        "runner_container_frames",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("container_id", sa.Integer(), sa.ForeignKey("runner_containers.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False, server_default="image/jpeg"),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("container_id", name="uq_runner_container_frames_container"),
    )
    op.create_table(
        "runner_container_images",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("runner_id", sa.Integer(), sa.ForeignKey("runners.id", ondelete="NO ACTION"), nullable=False),
        sa.Column("tag", sa.String(300), nullable=False),
        sa.Column("bot_id", sa.Integer(), nullable=True),
        sa.Column("commit_hash", sa.String(64), nullable=True),
        sa.Column("size_mb", sa.Float(), nullable=True),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("in_use", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("remove_requested", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
        sa.UniqueConstraint("runner_id", "tag", name="uq_runner_container_images_runner_tag"),
    )
    op.create_index("ix_runner_container_images_runner_id", "runner_container_images", ["runner_id"])


def downgrade() -> None:
    op.drop_index("ix_runner_container_images_runner_id", table_name="runner_container_images")
    op.drop_table("runner_container_images")
    op.drop_table("runner_container_frames")
