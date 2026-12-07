"""Rotação do token da máquina (S10): estado separado da tabela `runners` (que não muda; sem a tabela nova tudo segue igual).

- `requested_at`: o painel pediu a troca; o worker vê no heartbeat, gera o token novo, manda ao backend e reinicia.
- `previous_token_hash`: o token anterior continua valendo até o worker usar o novo uma vez (evita deixar a máquina
  sem autenticar se ela cair no meio da troca); depois é apagado.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BaseModelMixin, TimestampMixin


class RunnerTokenState(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "runner_token_states"

    runner_id: Mapped[int] = mapped_column(
        ForeignKey("runners.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    previous_token_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
