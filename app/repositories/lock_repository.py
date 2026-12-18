from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.lock import Lock
from app.services.task_rules import as_aware


class LockRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_id(self, lock_id: int) -> Lock | None:
        stmt = select(Lock).where(Lock.id == lock_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def get_active_by_key(self, lock_key: str, *, lock: bool = True) -> Lock | None:
        """Lock ativo da chave. `lock=False` lê sem trava: quem garante uma só trava ativa por chave é o índice único
        uq_locks_active_lock_key (plano de escala do banco, passo 4)."""
        stmt = (
            select(Lock)
            .where(Lock.lock_key == lock_key)
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
            .order_by(Lock.id.desc())
        )
        if lock:
            stmt = stmt.with_hint(Lock, "WITH (UPDLOCK, ROWLOCK, HOLDLOCK)", "mssql")
        return self.db.execute(stmt).scalars().first()

    def list_active_expired(self, now: datetime) -> list[Lock]:
        stmt = (
            select(Lock)
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
            .where(Lock.expires_at.is_not(None))
            .where(Lock.expires_at <= now)
        )
        return list(self.db.execute(stmt).scalars().all())

    def create(self, data: dict) -> Lock:
        lock = Lock(**data)
        self.db.add(lock)
        self.db.flush()
        self.db.refresh(lock)
        return lock

    def update(self, lock: Lock, data: dict) -> Lock:
        for field, value in data.items():
            setattr(lock, field, value)

        self.db.add(lock)
        self.db.flush()
        self.db.refresh(lock)
        return lock

    def release(self, lock: Lock, released_at: datetime) -> Lock:
        return self.update(
            lock,
            {
                "active": False,
                "released_at": released_at,
            },
        )

    def release_by_task_id(self, task_id: int, released_at: datetime) -> list[Lock]:
        stmt = (
            select(Lock)
            .where(Lock.owner_task_id == task_id)
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
        )
        locks = list(self.db.execute(stmt).scalars().all())

        for lock in locks:
            self.release(lock, released_at)

        return locks

    def renew_by_task_id(self, task_id: int, expires_at: datetime) -> int:
        stmt = (
            select(Lock)
            .where(Lock.owner_task_id == task_id)
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
        )
        locks = list(self.db.execute(stmt).scalars().all())
        # Escala do banco, passo 7: o prazo novo é "agora + timeout"; se o gravado já está a menos de
        # `lock_renew_min_seconds` dele, a renovação não muda nada que importe e não grava.
        min_gap = get_settings().lock_renew_min_seconds
        new = as_aware(expires_at)
        changed = False
        for lock in locks:
            current = as_aware(lock.expires_at)
            if min_gap > 0 and current is not None and new is not None and (new - current).total_seconds() < min_gap:
                continue
            lock.expires_at = expires_at
            self.db.add(lock)
            changed = True
        if changed:
            self.db.flush()
        return len(locks)

    def release_by_runner_id(self, runner_id: int, released_at: datetime) -> list[Lock]:
        """
        Libera todos os locks associados a um runner offline.

        Proteções aplicadas:
        - somente locks ativos
        - somente locks ainda não liberados
        - somente locks com owner_task_id preenchido
        """

        stmt = (
            select(Lock)
            .where(Lock.runner_id == runner_id)
            .where(Lock.active == True)
            .where(Lock.released_at.is_(None))
            .where(Lock.owner_task_id.is_not(None))
        )

        locks = list(self.db.execute(stmt).scalars().all())

        for lock in locks:
            self.release(lock, released_at)

        return locks
    
