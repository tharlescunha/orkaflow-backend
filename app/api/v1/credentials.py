from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_permission
from app.core.database import get_db
from app.core.login_throttle import client_ip
from app.services.audit_log_service import record_safely
from app.models.user import User
from app.schemas.credential import (
    BlockedCredentialRead,
    CredentialUnblockResult,
    CredentialCreate,
    CredentialItemCreate,
    CredentialItemRead,
    CredentialItemSecretRead,
    CredentialItemUpdate,
    CredentialRead,
    CredentialWithItemsRead,
    CredentialUpdate,
)
from app.services.credential_service import CredentialService

router = APIRouter(prefix="/credentials", tags=["Credentials"])


@router.get("/", response_model=list[CredentialRead])
def list_credentials(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    active: bool | None = Query(None),
    repository_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.list(
        skip=skip,
        limit=limit,
        active=active,
        repository_id=repository_id,
    )


@router.get("/blocked", response_model=list[BlockedCredentialRead])
def list_blocked_credentials(db: Session = Depends(get_db)):
    """Credenciais bloqueadas por senha errada/expirada ou usuário bloqueado (declarada antes de /{credential_id})."""
    return CredentialService(db).list_blocked()


@router.post("/{credential_id}/unblock", response_model=CredentialUnblockResult)
def unblock_credential(
    credential_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Desbloqueio manual: volta a 'não verificada' e reativa os agendamentos que a credencial pausou."""
    return CredentialService(db).unblock(credential_id, user_id=current_user.id)


@router.get("/{credential_id}", response_model=CredentialWithItemsRead)
def get_credential(
    credential_id: int,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.get(credential_id)


@router.post("/", response_model=CredentialRead, status_code=status.HTTP_201_CREATED)
def create_credential(
    payload: CredentialCreate,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.create(payload)


@router.put("/{credential_id}", response_model=CredentialRead)
def update_credential(
    credential_id: int,
    payload: CredentialUpdate,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.update(credential_id, payload)


@router.delete("/{credential_id}", response_model=CredentialRead)
def delete_credential(
    credential_id: int,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.delete(credential_id)


@router.get("/{credential_id}/items", response_model=list[CredentialItemRead])
def list_credential_items(
    credential_id: int,
    active: bool | None = Query(None),
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.list_items(credential_id, active=active)


@router.post(
    "/{credential_id}/items",
    response_model=CredentialItemRead,
    status_code=status.HTTP_201_CREATED,
)
def create_credential_item(
    credential_id: int,
    payload: CredentialItemCreate,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.create_item(credential_id, payload)


@router.put("/{credential_id}/items/{item_id}", response_model=CredentialItemRead)
def update_credential_item(
    credential_id: int,
    item_id: int,
    payload: CredentialItemUpdate,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.update_item(credential_id, item_id, payload)


@router.delete("/{credential_id}/items/{item_id}", response_model=CredentialItemRead)
def delete_credential_item(
    credential_id: int,
    item_id: int,
    db: Session = Depends(get_db),
):
    service = CredentialService(db)
    return service.delete_item(credential_id, item_id)


@router.get(
    "/{credential_id}/items/{item_id}/reveal",
    response_model=CredentialItemSecretRead,
)
def reveal_credential_item_secret(
    credential_id: int,
    item_id: int,
    request: Request,
    db: Session = Depends(get_db),
    # Revelar segredo é uma permissão própria (credentials:reveal); administrador continua podendo.
    current_user: User = Depends(require_permission("credentials", "reveal")),
):
    service = CredentialService(db)
    secret = service.reveal_item_secret(credential_id, item_id)
    # Quem revelou, de onde e qual item (nunca o valor).
    record_safely(
        db,
        entity_name="credential_item",
        entity_id=item_id,
        action="reveal",
        actor_user_id=current_user.id,
        description=f"Segredo revelado na credencial {credential_id}.",
        metadata={"credential_id": credential_id, "ip": client_ip(request)},
    )
    return secret
