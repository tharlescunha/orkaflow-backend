"""Gatilho de entrada (P5): e-mail novo numa caixa do Outlook ou arquivo novo numa pasta do SharePoint vira item da fila da
automação (P6) e dispara uma task.

Só funciona quando o servidor tem as variáveis `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID` e `GRAPH_CLIENT_SECRET` (aplicativo
registrado pela TI com permissão de leitura). Sem elas a tabela fica parada e nada muda.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin

TRIGGER_KINDS = ("mail", "sharepoint")


class InputTrigger(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "input_triggers"

    automation_id: Mapped[int] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # mail | sharepoint
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mailbox: Mapped[str | None] = mapped_column(String(200), nullable=True)  # e-mail da caixa (kind=mail)
    sender_contains: Mapped[str | None] = mapped_column(String(200), nullable=True)
    subject_contains: Mapped[str | None] = mapped_column(String(200), nullable=True)  # assunto (mail) ou nome do arquivo (sharepoint)
    site_id: Mapped[str | None] = mapped_column(String(300), nullable=True)  # ex.: contoso.sharepoint.com:/sites/Fiscal:
    folder_path: Mapped[str | None] = mapped_column(String(400), nullable=True)  # pasta dentro da biblioteca padrão do site
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    # Marca d'água: só o que chegou depois dela é lido. Vazia na criação; o primeiro ciclo a fixa em "agora" (sem histórico).
    cursor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    needs_task: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
