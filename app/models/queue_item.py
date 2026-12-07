"""Fila de entrada de uma automação (P6): itens que alguém (API, painel) coloca para os robôs processarem.

Ciclo: pending -> processing (reservado por uma task) -> success | business_error | system_error (resultado que o robô
reporta com maestro.item) ou canceled (retirado da fila antes de ser pego). Task que cai sem reportar devolve o item
para pending (até MAX_ATTEMPTS tentativas). Automação sem itens na fila segue exatamente como sempre.
"""
from sqlalchemy import ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin

QUEUE_STATUSES = ("pending", "processing", "success", "business_error", "system_error", "canceled")
MAX_ATTEMPTS = 3


class QueueItem(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "queue_items"
    # Um mesmo ref não pode estar aberto (pendente ou em andamento) duas vezes na mesma automação, nem em corrida.
    __table_args__ = (
        Index(
            "uq_queue_items_open_ref",
            "automation_id",
            "ref",
            unique=True,
            mssql_where=text("status IN ('pending','processing')"),
            sqlite_where=text("status IN ('pending','processing')"),
        ),
    )

    automation_id: Mapped[int] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    ref: Mapped[str] = mapped_column(String(200), nullable=False)
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON do item (até 20 KB)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
