"""Vencimento da senha de uma credencial (F2): tabela própria, `credentials` não muda.

`notified_stage` evita avisar de novo depois de reiniciar o serviço: None -> "warn" (faltam `warn_days` dias ou menos)
-> "expired" (venceu). Trocar a data de vencimento volta o aviso ao começo.
"""
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class CredentialExpiration(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "credential_expirations"

    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credentials.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    expires_on: Mapped[date] = mapped_column(Date, nullable=False)
    warn_days: Mapped[int] = mapped_column(Integer, nullable=False, default=7, server_default="7")
    notified_stage: Mapped[str | None] = mapped_column(String(10), nullable=True)
