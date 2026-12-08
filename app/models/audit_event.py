"""Auditoria automática: uma linha por alteração feita no sistema (quem, o quê, em qual item, de onde, com que resultado).

Tabela só de inclusão: nenhuma rota do sistema edita ou apaga estas linhas. `user_login` guarda o login no momento do fato
(continua legível mesmo que o usuário seja renomeado ou removido depois).
"""
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, utc_now


class AuditEvent(Base, BaseModelMixin):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_user_id_id", "user_id", "id"),
        Index("ix_audit_events_entity_id_id", "entity", "entity_id", "id"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=func.sysdatetimeoffset(), index=True
    )
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_login: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    # painel (login do usuário) | token (token de integração) | mcp (ferramenta de IA) | login (tentativa de entrar)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    token_prefix: Mapped[str | None] = mapped_column(String(20), nullable=True)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(400), nullable=False)
    entity: Mapped[str | None] = mapped_column(String(60), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Nome legível do item mexido (lido antes de apagar/alterar ou da resposta de criação), quando a rota é conhecida.
    entity_label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    action: Mapped[str | None] = mapped_column(String(60), nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # O que foi enviado, sem segredos (senha, token, valor de credencial/variável ficam como ***), cortado em 2000 caracteres.
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
