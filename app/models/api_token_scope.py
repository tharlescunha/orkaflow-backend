"""SG1: escopo opcional de um token de integração. Tabela nova; token sem linha = acesso completo (como sempre foi)."""
from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class ApiTokenScope(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "api_token_scopes"

    token_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("api_tokens.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    scope: Mapped[str] = mapped_column(String(20), nullable=False)  # read | operate
