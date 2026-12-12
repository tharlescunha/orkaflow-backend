"""Containers de execução que o worker Linux informa ao Regente (modo container).

O worker avisa quando um container começa, a cada poucos segundos enquanto vive e quando é destruído. O Regente não
conversa com o Podman: só registra o que o worker diz e deriva o resto (sem sinal, órfão). Tabela nova e isolada: sem
nenhum worker em modo container ela fica vazia e nada muda.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin

CONTAINER_RUNNING = "running"
CONTAINER_STOPPING = "stopping"
CONTAINER_REMOVED = "removed"
CONTAINER_STATES = (CONTAINER_RUNNING, CONTAINER_STOPPING, CONTAINER_REMOVED)


class RunnerContainer(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "runner_containers"
    __table_args__ = (UniqueConstraint("runner_id", "name", name="uq_runner_containers_runner_name"),)

    runner_id: Mapped[int] = mapped_column(ForeignKey("runners.id", ondelete="NO ACTION"), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    image: Mapped[str | None] = mapped_column(String(300), nullable=True)
    state: Mapped[str] = mapped_column(String(12), nullable=False, default=CONTAINER_RUNNING, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cpu_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    memory_mb: Mapped[float | None] = mapped_column(Float, nullable=True)


class RunnerContainerFrame(Base, BaseModelMixin, TimestampMixin):
    """Último quadro (tela) do robô de cada container. Uma linha por container, sobrescrita; some quando o container é
    destruído. Fica em tabela própria para a lista de containers nunca carregar a imagem."""

    __tablename__ = "runner_container_frames"

    container_id: Mapped[int] = mapped_column(
        ForeignKey("runner_containers.id", ondelete="NO ACTION"), nullable=False, unique=True
    )
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    content_type: Mapped[str] = mapped_column(String(50), nullable=False, default="image/jpeg")
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RunnerContainerImage(Base, BaseModelMixin, TimestampMixin):
    """Imagem de robô já montada num servidor (uma por versão/commit). O worker informa a lista; o painel pode pedir a
    remoção (`remove_requested`) e o worker a executa, nunca apagando imagem que algum container usa."""

    __tablename__ = "runner_container_images"
    __table_args__ = (UniqueConstraint("runner_id", "tag", name="uq_runner_container_images_runner_tag"),)

    runner_id: Mapped[int] = mapped_column(ForeignKey("runners.id", ondelete="NO ACTION"), nullable=False, index=True)
    tag: Mapped[str] = mapped_column(String(300), nullable=False)
    bot_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    commit_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size_mb: Mapped[float | None] = mapped_column(Float, nullable=True)
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    in_use: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    remove_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
