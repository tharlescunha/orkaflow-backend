"""Descrição e responsável de cada recurso do Azure (tela Azure > Serviços).

O Azure não sabe "para que serve" um recurso; isso é digitado na tela e guardado aqui. Chave: o id do recurso no Azure
(caminho completo, em minúsculas), então a nota sobrevive a renomeações do Regente e não depende de nenhuma outra tabela.
"""
from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, utc_now


class AzureResourceNote(Base, BaseModelMixin):
    __tablename__ = "azure_resource_notes"

    resource_id: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
