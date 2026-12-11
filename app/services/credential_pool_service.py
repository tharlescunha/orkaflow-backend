"""Pool de credenciais por sistema: reserva atômica, renovação, liberação em três estados e varredura.

Regras (plano de containers, seção 4):
- uma linha de posse por credencial, trocada por UPDATE condicional (CAS): dois workers disputando o mesmo usuário nunca
  ganham os dois (rowcount decide);
- só volta a ficar livre quando o container comprovadamente morreu: ativo -> liberando -> livre. Quem confirma é o worker
  (container destruído); quando o fim vem do backend (watchdog, parada) passa por "liberando" até a confirmação ou o prazo;
- a posse tem prazo próprio, renovado por progresso real, não só pelo batimento do worker;
- nenhum segredo passa por aqui: só ids, rótulos e estados.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.enums import TaskStatus
from app.models.credential import Credential
from app.models.credential_pool import (
    LEASE_ACTIVE,
    LEASE_FREE,
    LEASE_RELEASING,
    CredentialLease,
    CredentialPool,
    CredentialPoolMember,
)
from app.models.task import Task

logger = logging.getLogger("orkaflow.credential_pool")

# Credenciais que o robô já mostrou que não servem: não entram no sorteio (insistir pode bloquear o usuário).
UNUSABLE_STATUSES = ("invalida", "senha_incorreta", "senha_expirada", "usuario_bloqueado")
FINAL_TASK_STATUSES = (
    TaskStatus.FINISHED, TaskStatus.ERROR, TaskStatus.TIMEOUT, TaskStatus.FORCED_STOP, TaskStatus.CANCELED,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def release_leases_after_final(db: Session, task_id: int, *, container_confirmed: bool = False) -> None:
    """Chamado DEPOIS do commit que gravou o fim da task. Desligado (flag) = não faz nada. Nunca levanta: um erro aqui
    não pode desfazer nem atrapalhar o fechamento da task; a varredura do watchdog é a rede de segurança."""
    from app.core.config import get_settings

    if not get_settings().credential_pool_enabled:
        return
    try:
        CredentialPoolService(db).release_for_task(task_id, container_confirmed=container_confirmed)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Falha ao liberar as posses de credencial da task #%s (a varredura corrige)", task_id)


def sweep_leases(db: Session) -> dict[str, int]:
    """Varredura do watchdog. Desligado (flag) = zeros. Nunca levanta."""
    from app.core.config import get_settings

    if not get_settings().credential_pool_enabled:
        return {"freed": 0, "releasing": 0}
    try:
        counts = CredentialPoolService(db).sweep()
        db.commit()
        return counts
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Falha na varredura das posses de credencial")
        return {"freed": 0, "releasing": 0}


class CredentialPoolService:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------ cadastro
    def get_pool(self, pool_id: int) -> CredentialPool | None:
        return self.db.get(CredentialPool, pool_id)

    def create_pool(self, *, name: str, system: str, repository_id: int, lease_ttl_seconds: int = 1800,
                    release_grace_seconds: int = 120) -> CredentialPool:
        pool = CredentialPool(
            name=name.strip(), system=system.strip(), repository_id=repository_id, active=True,
            lease_ttl_seconds=max(60, int(lease_ttl_seconds)), release_grace_seconds=max(10, int(release_grace_seconds)),
        )
        self.db.add(pool)
        self.db.flush()
        return pool

    def update_pool(self, pool_id: int, **fields) -> CredentialPool | None:
        pool = self.get_pool(pool_id)
        if pool is None:
            return None
        for key in ("name", "system", "active", "lease_ttl_seconds", "release_grace_seconds"):
            if fields.get(key) is not None:
                setattr(pool, key, fields[key])
        self.db.flush()
        return pool

    def list_pools(self) -> list[CredentialPool]:
        return list(self.db.execute(select(CredentialPool).order_by(CredentialPool.name.asc())).scalars())

    def counts(self, pool_id: int) -> dict[str, int]:
        """Livres, em uso, em liberação e indisponíveis (inativos ou com problema de senha). Sem segredo."""
        counts = {"free": 0, "active": 0, "releasing": 0, "unavailable": 0}
        for row in self.snapshot(pool_id):
            usable = (
                row["member_active"] and row["credential_active"] and row["credential_status"] not in UNUSABLE_STATUSES
            )
            if row["state"] in (LEASE_ACTIVE, LEASE_RELEASING):
                counts[row["state"]] += 1
            elif usable:
                counts["free"] += 1
            else:
                counts["unavailable"] += 1
        return counts

    def pool_ids_of_credential(self, credential_id: int) -> list[int]:
        """Pools ativos de que a credencial é membro ativo (vazio = credencial fora de pool, regra antiga)."""
        return [
            row[0]
            for row in self.db.execute(
                select(CredentialPool.id)
                .join(CredentialPoolMember, CredentialPoolMember.pool_id == CredentialPool.id)
                .where(
                    CredentialPoolMember.credential_id == credential_id,
                    CredentialPoolMember.active == True,  # noqa: E712
                    CredentialPool.active == True,  # noqa: E712
                )
            ).all()
        ]

    def find_pool_for_system(self, repository_id: int, system: str) -> CredentialPool | None:
        return self.db.execute(
            select(CredentialPool)
            .where(
                CredentialPool.repository_id == repository_id,
                CredentialPool.system == system.strip(),
                CredentialPool.active == True,  # noqa: E712
            )
            .order_by(CredentialPool.id.asc())
        ).scalars().first()

    @staticmethod
    def declared_pool_ref(task) -> int | str | None:
        """O pool que a automação pede nos parâmetros da task (`dados_acesso.credential_pool`), se pedir.

        Só vale quando não há `credential_id` fixo e há `itens`; é a mesma regra que o worker aplica."""
        import json

        for param in getattr(task, "parameters", None) or []:
            raw = getattr(param, "parameter_value", None)
            if not raw or not isinstance(raw, str) or "credential_pool" not in raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            dados = parsed.get("dados_acesso") if isinstance(parsed, dict) else None
            if not isinstance(dados, dict):
                continue
            ref = dados.get("credential_pool")
            if ref and not dados.get("credential_id") and isinstance(dados.get("itens"), dict) and dados["itens"]:
                return ref
        return None

    def resolve_pool_ref(self, repository_id: int, ref: int | str) -> CredentialPool | None:
        if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
            pool = self.get_pool(int(ref))
            return pool if pool is not None and pool.active else None
        return self.find_pool_for_system(repository_id, str(ref))

    def has_free(self, pool_id: int) -> bool:
        """Leitura (sem reservar): existe usuário utilizável e livre? Serve para não pegar task que ficaria parada."""
        rows = self.db.execute(
            select(CredentialPoolMember.credential_id)
            .join(Credential, Credential.id == CredentialPoolMember.credential_id)
            .where(
                CredentialPoolMember.pool_id == pool_id,
                CredentialPoolMember.active == True,  # noqa: E712
                Credential.active == True,  # noqa: E712
                Credential.status.not_in(UNUSABLE_STATUSES),
            )
        ).all()
        if not rows:
            return False
        ids = [r[0] for r in rows]
        busy = self.db.execute(
            select(CredentialLease.credential_id).where(
                CredentialLease.credential_id.in_(ids), CredentialLease.state != LEASE_FREE
            )
        ).all()
        return len(busy) < len(ids)

    def lease_expires_at(self, credential_id: int) -> datetime | None:
        lease = self.db.execute(
            select(CredentialLease).where(CredentialLease.credential_id == credential_id)
        ).scalar_one_or_none()
        return lease.expires_at if lease is not None else None

    def add_member(self, pool_id: int, credential_id: int, priority: int = 0) -> CredentialPoolMember:
        pool = self.get_pool(pool_id)
        credential = self.db.get(Credential, credential_id)
        if pool is None or credential is None:
            raise ValueError("Pool ou credencial não encontrados.")
        if credential.repository_id != pool.repository_id:
            raise ValueError("A credencial é de outro repositório e não pode entrar neste pool.")
        member = self.db.execute(
            select(CredentialPoolMember).where(
                CredentialPoolMember.pool_id == pool_id, CredentialPoolMember.credential_id == credential_id
            )
        ).scalar_one_or_none()
        if member is None:
            member = CredentialPoolMember(pool_id=pool_id, credential_id=credential_id, priority=priority, active=True)
            self.db.add(member)
        else:
            member.priority = priority
            member.active = True
        self.db.flush()
        self._ensure_lease(credential_id)
        return member

    def remove_member(self, pool_id: int, credential_id: int) -> bool:
        """Desativa o membro (não apaga: a posse em andamento continua valendo até terminar)."""
        member = self.db.execute(
            select(CredentialPoolMember).where(
                CredentialPoolMember.pool_id == pool_id, CredentialPoolMember.credential_id == credential_id
            )
        ).scalar_one_or_none()
        if member is None:
            return False
        member.active = False
        self.db.flush()
        return True

    def _ensure_lease(self, credential_id: int) -> CredentialLease:
        lease = self.db.execute(
            select(CredentialLease).where(CredentialLease.credential_id == credential_id)
        ).scalar_one_or_none()
        if lease is not None:
            return lease
        try:
            with self.db.begin_nested():
                lease = CredentialLease(credential_id=credential_id, state=LEASE_FREE)
                self.db.add(lease)
                self.db.flush()
            return lease
        except IntegrityError:  # outro processo criou ao mesmo tempo
            return self.db.execute(
                select(CredentialLease).where(CredentialLease.credential_id == credential_id)
            ).scalar_one()

    # ------------------------------------------------------------------ reserva
    def acquire(self, pool_id: int, *, task_id: int, runner_id: int | None, holder: str | None = None) -> int | None:
        """Reserva uma credencial livre do pool para a task. Devolve o id da credencial ou None se não há livre.

        Idempotente: repetir a chamada da mesma task devolve a mesma credencial. Quem pede deve chamar por último no
        claim, na mesma transação (task que perde a disputa não segura posse)."""
        pool = self.get_pool(pool_id)
        if pool is None or not pool.active:
            return None

        already = self.db.execute(
            select(CredentialLease).where(
                CredentialLease.task_id == task_id, CredentialLease.pool_id == pool_id,
                CredentialLease.state == LEASE_ACTIVE,
            )
        ).scalars().first()
        if already is not None:
            return already.credential_id

        now = _now()
        rows = self.db.execute(
            select(CredentialPoolMember.credential_id)
            .join(Credential, Credential.id == CredentialPoolMember.credential_id)
            .where(
                CredentialPoolMember.pool_id == pool_id,
                CredentialPoolMember.active == True,  # noqa: E712
                Credential.active == True,  # noqa: E712
                Credential.status.not_in(UNUSABLE_STATUSES),
            )
            .order_by(CredentialPoolMember.priority.desc(), CredentialPoolMember.credential_id.asc())
        ).all()

        for (credential_id,) in rows:
            self._ensure_lease(credential_id)
            result = self.db.execute(
                update(CredentialLease)
                .where(and_(CredentialLease.credential_id == credential_id, CredentialLease.state == LEASE_FREE))
                .values(
                    state=LEASE_ACTIVE, pool_id=pool_id, task_id=task_id, runner_id=runner_id,
                    holder=(holder or "")[:200] or None, acquired_at=now,
                    expires_at=now + timedelta(seconds=pool.lease_ttl_seconds), release_deadline_at=None,
                    updated_at=now,
                )
            )
            if result.rowcount == 1:
                self.db.flush()
                return credential_id
        return None

    def holds(self, task_id: int, credential_id: int) -> bool:
        """Cerca (fencing): a credencial só sai para a task que tem a posse ativa dela."""
        lease = self.db.execute(
            select(CredentialLease).where(
                CredentialLease.credential_id == credential_id, CredentialLease.task_id == task_id,
                CredentialLease.state == LEASE_ACTIVE,
            )
        ).scalar_one_or_none()
        if lease is None:
            return False
        expires = _aware(lease.expires_at)
        return expires is None or expires > _now()

    def renew(self, task_id: int) -> int:
        """Estende o prazo das posses ativas da task (chamar quando há progresso real). Devolve quantas renovou."""
        now = _now()
        leases = self.db.execute(
            select(CredentialLease, CredentialPool)
            .join(CredentialPool, CredentialPool.id == CredentialLease.pool_id)
            .where(CredentialLease.task_id == task_id, CredentialLease.state == LEASE_ACTIVE)
        ).all()
        for lease, pool in leases:
            lease.expires_at = now + timedelta(seconds=pool.lease_ttl_seconds)
        if leases:
            self.db.flush()
        return len(leases)

    # ------------------------------------------------------------------ liberação
    def release_for_task(self, task_id: int, *, container_confirmed: bool) -> int:
        """Fim da task. Com o container confirmado morto, libera direto; sem confirmação, vai para "liberando"
        com prazo. Devolve quantas posses mudaram. Seguro chamar várias vezes."""
        now = _now()
        leases = self.db.execute(
            select(CredentialLease, CredentialPool)
            .outerjoin(CredentialPool, CredentialPool.id == CredentialLease.pool_id)
            .where(CredentialLease.task_id == task_id, CredentialLease.state.in_((LEASE_ACTIVE, LEASE_RELEASING)))
        ).all()
        changed = 0
        for lease, pool in leases:
            if container_confirmed:
                self._free(lease)
                changed += 1
            elif lease.state == LEASE_ACTIVE:
                grace = pool.release_grace_seconds if pool is not None else 120
                lease.state = LEASE_RELEASING
                lease.release_deadline_at = now + timedelta(seconds=grace)
                changed += 1
        if changed:
            self.db.flush()
        return changed

    def release_manual(self, credential_id: int) -> bool:
        """Liberação manual pelo operador (a tela confirma e audita). Devolve False se já estava livre."""
        lease = self.db.execute(
            select(CredentialLease).where(CredentialLease.credential_id == credential_id)
        ).scalar_one_or_none()
        if lease is None or lease.state == LEASE_FREE:
            return False
        self._free(lease)
        self.db.flush()
        return True

    @staticmethod
    def _free(lease: CredentialLease) -> None:
        lease.state = LEASE_FREE
        lease.pool_id = None
        lease.task_id = None
        lease.runner_id = None
        lease.holder = None
        lease.acquired_at = None
        lease.expires_at = None
        lease.release_deadline_at = None

    def sweep(self) -> dict[str, int]:
        """Varredura periódica: nada fica preso para sempre.

        - "liberando" que passou do prazo vira livre (o worker não confirmou a tempo);
        - ativa com prazo vencido, ou cuja task já terminou, vai para "liberando" (nunca direto para livre: o container
          pode estar vivo)."""
        now = _now()
        counts = {"freed": 0, "releasing": 0}

        for lease in self.db.execute(
            select(CredentialLease).where(CredentialLease.state == LEASE_RELEASING)
        ).scalars():
            deadline = _aware(lease.release_deadline_at)
            if deadline is None or deadline <= now:
                self._free(lease)
                counts["freed"] += 1

        active = self.db.execute(
            select(CredentialLease, CredentialPool, Task.status)
            .outerjoin(CredentialPool, CredentialPool.id == CredentialLease.pool_id)
            .outerjoin(Task, Task.id == CredentialLease.task_id)
            .where(CredentialLease.state == LEASE_ACTIVE)
        ).all()
        for lease, pool, task_status in active:
            expired = _aware(lease.expires_at) is not None and _aware(lease.expires_at) <= now
            task_gone = task_status is None or task_status in FINAL_TASK_STATUSES
            if expired or task_gone:
                grace = pool.release_grace_seconds if pool is not None else 120
                lease.state = LEASE_RELEASING
                lease.release_deadline_at = now + timedelta(seconds=grace)
                counts["releasing"] += 1

        if counts["freed"] or counts["releasing"]:
            self.db.flush()
        return counts

    # ------------------------------------------------------------------ consulta
    def snapshot(self, pool_id: int) -> list[dict]:
        """Quem está com quem, desde quando (para a tela). Sem segredo."""
        rows = self.db.execute(
            select(CredentialPoolMember, Credential, CredentialLease)
            .join(Credential, Credential.id == CredentialPoolMember.credential_id)
            .outerjoin(CredentialLease, CredentialLease.credential_id == CredentialPoolMember.credential_id)
            .where(CredentialPoolMember.pool_id == pool_id)
            .order_by(CredentialPoolMember.priority.desc(), CredentialPoolMember.credential_id.asc())
        ).all()
        result = []
        for member, credential, lease in rows:
            result.append(
                {
                    "credential_id": credential.id,
                    "label": credential.label,
                    "member_active": bool(member.active),
                    "credential_active": bool(credential.active),
                    "credential_status": credential.status,
                    "priority": member.priority,
                    "state": lease.state if lease is not None else LEASE_FREE,
                    "task_id": lease.task_id if lease is not None else None,
                    "runner_id": lease.runner_id if lease is not None else None,
                    "since": lease.acquired_at if lease is not None else None,
                    "expires_at": lease.expires_at if lease is not None else None,
                }
            )
        return result
