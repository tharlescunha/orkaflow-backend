"""UX7: saúde da máquina informada pelo worker no batimento (disco, chaves opcionais ligadas, início). Tabela nova e isolada."""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class RunnerHealthInfo(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "runner_health_infos"

    runner_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("runners.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    disk_free_gb: Mapped[float | None] = mapped_column(Float, nullable=True)
    disk_total_gb: Mapped[float | None] = mapped_column(Float, nullable=True)
    optional_flags: Mapped[str | None] = mapped_column(String(300), nullable=True)
    worker_started_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
