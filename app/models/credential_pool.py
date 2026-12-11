"""Pool de credenciais por sistema (modo container).

No Windows a credencial é fixa por máquina. No container não há máquina fixa: o robô pede "uma credencial livre do
sistema X" e o Regente entrega uma. A posse é uma linha por credencial (`credential_leases`) tomada por CAS, e só volta a
ficar livre depois que o container comprovadamente morreu (ativo -> liberando -> livre).

Tabelas novas e isoladas; nada existente muda e a flag CREDENTIAL_POOL_ENABLED liga o uso.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, BaseModelMixin, TimestampMixin

LEASE_FREE = "free"
LEASE_ACTIVE = "active"
LEASE_RELEASING = "releasing"
LEASE_STATES = (LEASE_FREE, LEASE_ACTIVE, LEASE_RELEASING)


class CredentialPool(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "credential_pools"

    name: Mapped[str] = mapped_column(String(150), nullable=False, unique=True)
    system: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    repository_id: Mapped[int] = mapped_column(ForeignKey("repositories.id", ondelete="NO ACTION"), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Prazo da posse; renovado por progresso real do robô, não só pelo batimento do worker.
    lease_ttl_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    # Depois que o backend decide encerrar (watchdog, parada), espera o worker confirmar o container morto até aqui.
    release_grace_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=120)

    members = relationship("CredentialPoolMember", back_populates="pool", cascade="all, delete-orphan")


class CredentialPoolMember(Base, BaseModelMixin, TimestampMixin):
    __tablename__ = "credential_pool_members"
    __table_args__ = (UniqueConstraint("pool_id", "credential_id", name="uq_credential_pool_members_pool_credential"),)

    pool_id: Mapped[int] = mapped_column(ForeignKey("credential_pools.id", ondelete="CASCADE"), nullable=False, index=True)
    credential_id: Mapped[int] = mapped_column(ForeignKey("credentials.id", ondelete="NO ACTION"), nullable=False, index=True)
    # Maior primeiro.
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    pool = relationship("CredentialPool", back_populates="members")


class CredentialLease(Base, BaseModelMixin, TimestampMixin):
    """Posse de UMA credencial. Uma linha por credencial; a troca de dono é um UPDATE condicional (CAS)."""

    __tablename__ = "credential_leases"

    credential_id: Mapped[int] = mapped_column(
        ForeignKey("credentials.id", ondelete="NO ACTION"), nullable=False, unique=True
    )
    state: Mapped[str] = mapped_column(String(12), nullable=False, default=LEASE_FREE, index=True)
    pool_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    runner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    holder: Mapped[str | None] = mapped_column(String(200), nullable=True)
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    release_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
