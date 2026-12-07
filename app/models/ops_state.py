"""Estado operacional em tabelas próprias (ES1/ES2): batimento dos serviços de fundo e concessão de processo único.

Tabelas novas e isoladas: nenhuma tabela existente muda; sem elas tudo segue como antes (o código falha aberto).
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class BackgroundHeartbeat(Base, BaseModelMixin, TimestampMixin):
    """Último batimento de cada serviço de fundo (dispatcher, watchdog...), visível pela API em qualquer servidor."""

    __tablename__ = "background_heartbeats"

    service: Mapped[str] = mapped_column(String(60), nullable=False, unique=True, index=True)
    host: Mapped[str | None] = mapped_column(String(120), nullable=True)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)


class BackgroundLease(Base, BaseModelMixin, TimestampMixin):
    """Concessão com prazo: só o processo de fundo que a detém roda; o outro fica de reserva (failover Azure/Linux)."""

    __tablename__ = "background_leases"

    name: Mapped[str] = mapped_column(String(60), nullable=False, unique=True, index=True)
    holder: Mapped[str] = mapped_column(String(200), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
