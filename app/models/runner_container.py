"""Containers de execução que o worker Linux informa ao Regente (modo container).

O worker avisa quando um container começa, a cada poucos segundos enquanto vive e quando é destruído. O Regente não
conversa com o Podman: só registra o que o worker diz e deriva o resto (sem sinal, órfão). Tabela nova e isolada: sem
nenhum worker em modo container ela fica vazia e nada muda.
"""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, UniqueConstraint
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
