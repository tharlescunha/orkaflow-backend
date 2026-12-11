"""Pool de credenciais por sistema (modo container): cadastro, quem está com quem e liberação manual.

Nenhuma rota devolve segredo. Escrita exige a permissão de editar credenciais; a liberação manual fica na auditoria.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_permission
from app.core.database import get_db
from app.core.exceptions import NotFoundException, ValidationException
from app.models.credential import Credential
from app.models.user import User
from app.schemas.credential_pool import (
    CredentialPoolCreate,
    CredentialPoolDetail,
    CredentialPoolMemberRead,
    CredentialPoolMemberSet,
    CredentialPoolRead,
    CredentialPoolUpdate,
    CredentialReleaseResult,
)
from app.services.audit_log_service import record_safely
from app.services.credential_pool_service import CredentialPoolService

router = APIRouter(prefix="/credential-pools", tags=["Credential Pools"])


def _read(service: CredentialPoolService, pool) -> CredentialPoolRead:
    base = CredentialPoolRead.model_validate(pool).model_dump(exclude={"counts"})
    return CredentialPoolRead(**base, counts=service.counts(pool.id))


def _pool_or_404(service: CredentialPoolService, pool_id: int):
    pool = service.get_pool(pool_id)
    if pool is None:
        raise NotFoundException("Pool de credenciais não encontrado.")
    return pool


@router.get("/", response_model=list[CredentialPoolRead])
def list_pools(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = CredentialPoolService(db)
    return [_read(service, pool) for pool in service.list_pools()]


@router.post("/", response_model=CredentialPoolRead, status_code=201)
def create_pool(
    payload: CredentialPoolCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("credentials", "edit")),
):
    service = CredentialPoolService(db)
    if any(pool.name == payload.name for pool in service.list_pools()):
        raise ValidationException("Já existe um pool com esse nome.")
    pool = service.create_pool(
        name=payload.name, system=payload.system, repository_id=payload.repository_id,
        lease_ttl_seconds=payload.lease_ttl_seconds, release_grace_seconds=payload.release_grace_seconds,
    )
    db.commit()
    record_safely(
        db, entity_name="credential_pool", entity_id=pool.id, action="create", actor_user_id=current_user.id,
        description=f"Pool '{pool.name}' criado para o sistema '{pool.system}'.",
    )
    return _read(service, pool)


@router.get("/{pool_id}", response_model=CredentialPoolDetail)
def get_pool(pool_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = CredentialPoolService(db)
    pool = _pool_or_404(service, pool_id)
    rows = service.snapshot(pool.id)
    base = CredentialPoolRead.model_validate(pool).model_dump(exclude={"counts"})
    return CredentialPoolDetail(
        **base, counts=service.counts(pool.id), members=[CredentialPoolMemberRead(**row) for row in rows]
    )


@router.put("/{pool_id}", response_model=CredentialPoolRead)
def update_pool(
    pool_id: int,
    payload: CredentialPoolUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("credentials", "edit")),
):
    service = CredentialPoolService(db)
    _pool_or_404(service, pool_id)
    pool = service.update_pool(pool_id, **payload.model_dump(exclude_unset=True))
    db.commit()
    record_safely(
        db, entity_name="credential_pool", entity_id=pool_id, action="update", actor_user_id=current_user.id,
        description=f"Pool '{pool.name}' alterado.",
    )
    return _read(service, pool)


@router.put("/{pool_id}/members/{credential_id}", response_model=CredentialPoolDetail)
def set_member(
    pool_id: int,
    credential_id: int,
    payload: CredentialPoolMemberSet,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("credentials", "edit")),
):
    service = CredentialPoolService(db)
    pool = _pool_or_404(service, pool_id)
    if db.get(Credential, credential_id) is None:
        raise NotFoundException("Credencial não encontrada.")
    try:
        service.add_member(pool_id, credential_id, priority=payload.priority)
    except ValueError as exc:
        raise ValidationException(str(exc)) from exc
    db.commit()
    record_safely(
        db, entity_name="credential_pool", entity_id=pool_id, action="set_member", actor_user_id=current_user.id,
        description=f"Credencial #{credential_id} no pool '{pool.name}' (prioridade {payload.priority}).",
    )
    return get_pool(pool_id, db, current_user)


@router.delete("/{pool_id}/members/{credential_id}", response_model=CredentialPoolDetail)
def remove_member(
    pool_id: int,
    credential_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("credentials", "edit")),
):
    """Tira do sorteio (não apaga): uma posse em andamento continua valendo até a task terminar."""
    service = CredentialPoolService(db)
    pool = _pool_or_404(service, pool_id)
    if not service.remove_member(pool_id, credential_id):
        raise NotFoundException("A credencial não é membro deste pool.")
    db.commit()
    record_safely(
        db, entity_name="credential_pool", entity_id=pool_id, action="remove_member", actor_user_id=current_user.id,
        description=f"Credencial #{credential_id} tirada do pool '{pool.name}'.",
    )
    return get_pool(pool_id, db, current_user)


@router.post("/{pool_id}/credentials/{credential_id}/release", response_model=CredentialReleaseResult)
def release_credential(
    pool_id: int,
    credential_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("credentials", "edit")),
):
    """Liberação manual do usuário (a tela confirma antes). Use só com o container comprovadamente parado: liberar um
    usuário que ainda está em uso deixa dois robôs com a mesma sessão. Fica na auditoria."""
    service = CredentialPoolService(db)
    pool = _pool_or_404(service, pool_id)
    if credential_id not in {row["credential_id"] for row in service.snapshot(pool_id)}:
        raise NotFoundException("A credencial não é membro deste pool.")
    released = service.release_manual(credential_id)
    db.commit()
    if released:
        record_safely(
            db, entity_name="credential_pool", entity_id=pool_id, action="release_manual", actor_user_id=current_user.id,
            description=f"Credencial #{credential_id} liberada manualmente no pool '{pool.name}'.",
        )
    return CredentialReleaseResult(released=released)
