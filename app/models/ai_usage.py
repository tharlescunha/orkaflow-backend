"""Telemetria do Claude Code (OpenTelemetry) que o time envia ao Regente: consumo de tokens por pessoa, projeto e modelo.

Guarda tudo que a máquina envia (números, nomes técnicos, plano, sistema, terminal...), MENOS o texto: pedidos, respostas,
parâmetros e conteúdo de ferramentas NUNCA são gravados (o serviço de recebimento descarta esses campos).

Cada linha tem `dedupe_key`: hash do evento. Reenvio do mesmo lote (nova tentativa do cliente) não duplica nada.
"""
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, utc_now


class _Identity:
    """Quem e onde: igual em todas as tabelas."""

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    user_email: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    repo_name: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    repo_url: Mapped[str | None] = mapped_column(String(400), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    entrypoint: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class _Extra:
    """Todos os demais campos que chegaram (JSON), sem texto de conteúdo. Eventos guardam isso em `attrs`."""

    extra: Mapped[str | None] = mapped_column(Text, nullable=True)


class AiUsageCall(Base, BaseModelMixin, _Identity, _Extra):
    """Uma chamada ao modelo (evento `api_request`)."""

    __tablename__ = "ai_usage_calls"

    prompt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    query_source: Mapped[str | None] = mapped_column(String(40), nullable=True)  # main, subagent, auxiliary...
    effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    speed: Mapped[str | None] = mapped_column(String(16), nullable=True)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cache_creation_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cache_creation_5m_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cache_creation_1h_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cost_usd_micros: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)  # estimado; o plano é fixo
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AiUsageToolCall(Base, BaseModelMixin, _Identity, _Extra):
    """Uma ferramenta usada (evento `tool_result`): qual foi, quanto demorou e o tamanho do que devolveu."""

    __tablename__ = "ai_usage_tool_calls"

    prompt_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    success: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1/0, sem Boolean para não depender do dialeto
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    result_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Só com a opção de detalhes das ferramentas ligada na telemetria: caminho do arquivo lido/editado.
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)


class AiUsageSession(Base, BaseModelMixin, _Identity, _Extra):
    """Início de sessão (métrica `session.count`): nova, retomada ou continuada."""

    __tablename__ = "ai_usage_sessions"

    start_type: Mapped[str | None] = mapped_column(String(24), nullable=True)


class AiUsageEvent(Base, BaseModelMixin, _Identity):
    """Outros eventos úteis: compactação, erros de chamada, subagentes, decisões de edição. `attrs` guarda só campos seguros."""

    __tablename__ = "ai_usage_events"

    event_name: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    attrs: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON curto


class AiUsageMetric(Base, BaseModelMixin, _Identity, _Extra):
    """Contadores que não vêm por chamada: linhas de código, commits, pull requests e tempo ativo."""

    __tablename__ = "ai_usage_metrics"

    metric: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    kind: Mapped[str | None] = mapped_column(String(40), nullable=True)  # added/removed, user/cli...
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    value: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
