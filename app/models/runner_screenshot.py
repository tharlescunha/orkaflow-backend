"""Último print de tela de cada máquina, fora da linha de `runners` (escala do banco, passo 6).

Antes a imagem (cerca de 200 KB) e o horário ficavam na própria linha da máquina, a mesma que o heartbeat e o claim
disputam: cada print era mais um UPDATE nessa linha quente. Aqui há uma linha por máquina, só do print. Sem chave
estrangeira de propósito (não pega trava na linha da máquina); a linha some junto com a máquina na remoção.
`digest` é o resumo da imagem: imagem igual à gravada só atualiza o horário, sem regravar a imagem.
"""
from datetime import datetime

from sqlalchemy import DateTime, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RunnerScreenshot(Base):
    __tablename__ = "runner_screenshots"

    runner_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # deferred: só sai do banco quando a rota do print pede a imagem.
    image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    digest: Mapped[str | None] = mapped_column(String(32), nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
