"""Telemetria do Claude Code: tabelas ai_usage_* (consumo de tokens por pessoa, projeto e modelo)

Revision ID: b9d1f3a5c7e8
Revises: e6a8c0d2f4b7
Create Date: 2026-12-09 09:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b9d1f3a5c7e8"
down_revision: Union[str, Sequence[str], None] = "e6a8c0d2f4b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("ai_usage_calls", "ai_usage_tool_calls", "ai_usage_sessions", "ai_usage_events", "ai_usage_metrics")


def _identity() -> list[sa.Column]:
    return [
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_email", sa.String(200), nullable=True),
        sa.Column("session_id", sa.String(64), nullable=True),
        sa.Column("repo_name", sa.String(200), nullable=True),
        sa.Column("repo_url", sa.String(400), nullable=True),
        sa.Column("app_version", sa.String(32), nullable=True),
        sa.Column("entrypoint", sa.String(40), nullable=True),
        sa.Column("dedupe_key", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.sysdatetimeoffset()),
    ]


def _table(name: str, *columns: sa.Column, extra_indexes: tuple[str, ...] = ()) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        *_identity(),
        *columns,
        sa.UniqueConstraint("dedupe_key", name=f"uq_{name}_dedupe_key"),
    )
    for column in ("occurred_at", "user_email", "session_id", "repo_name", *extra_indexes):
        op.create_index(f"ix_{name}_{column}", name, [column])


def upgrade() -> None:
    # Tabelas novas e isoladas: nada existente muda; o código antigo nem as conhece.
    big = sa.BigInteger()
    zero = sa.text("0")
    _table(
        "ai_usage_calls",
        sa.Column("prompt_id", sa.String(64), nullable=True),
        sa.Column("request_id", sa.String(80), nullable=True),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("query_source", sa.String(40), nullable=True),
        sa.Column("effort", sa.String(16), nullable=True),
        sa.Column("speed", sa.String(16), nullable=True),
        sa.Column("input_tokens", big, nullable=False, server_default=zero),
        sa.Column("output_tokens", big, nullable=False, server_default=zero),
        sa.Column("cache_read_tokens", big, nullable=False, server_default=zero),
        sa.Column("cache_creation_tokens", big, nullable=False, server_default=zero),
        sa.Column("cache_creation_5m_tokens", big, nullable=False, server_default=zero),
        sa.Column("cache_creation_1h_tokens", big, nullable=False, server_default=zero),
        sa.Column("cost_usd_micros", big, nullable=False, server_default=zero),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        extra_indexes=("model",),
    )
    _table(
        "ai_usage_tool_calls",
        sa.Column("prompt_id", sa.String(64), nullable=True),
        sa.Column("tool_name", sa.String(80), nullable=False),
        sa.Column("success", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("input_size_bytes", big, nullable=True),
        sa.Column("result_size_bytes", big, nullable=True),
        sa.Column("file_path", sa.String(500), nullable=True),
        extra_indexes=("tool_name",),
    )
    _table("ai_usage_sessions", sa.Column("start_type", sa.String(24), nullable=True))
    _table(
        "ai_usage_events",
        sa.Column("event_name", sa.String(60), nullable=False),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("attrs", sa.Text(), nullable=True),
        extra_indexes=("event_name",),
    )
    _table(
        "ai_usage_metrics",
        sa.Column("metric", sa.String(60), nullable=False),
        sa.Column("kind", sa.String(40), nullable=True),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("value", sa.Float(), nullable=False, server_default=zero),
        extra_indexes=("metric",),
    )


def downgrade() -> None:
    for name in reversed(TABLES):
        op.drop_table(name)
