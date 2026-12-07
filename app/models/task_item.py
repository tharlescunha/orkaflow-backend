"""Item processado numa execução (maestro.item): um pedido, uma nota, uma linha... com o resultado de cada um.

Resultado: success, business_error (a área resolve: dado inválido, regra de negócio) ou system_error (o técnico resolve:
portal fora, robô quebrou). Só o que o robô reporta; tasks sem `maestro.item` seguem só com os dois contadores de sempre.
"""
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin

ITEM_STATUSES = ("success", "business_error", "system_error")


class TaskItem(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "task_items"

    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    ref: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
