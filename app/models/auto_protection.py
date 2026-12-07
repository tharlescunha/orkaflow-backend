"""Proteções automáticas (AU3/AU4): disjuntor por automação e quarentena de máquina. Tabela nova e isolada.

kind = "breaker" (target_id = automação) ou "quarantine" (target_id = máquina).
state = "open" (bloqueado) ou "half" (disjuntor: deixa passar UMA tentativa para ver se voltou).
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class AutoProtection(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "auto_protections"
    __table_args__ = (UniqueConstraint("kind", "target_id", name="uq_auto_protections_kind_target"),)

    kind: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    target_id: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(10), nullable=False, default="open")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
