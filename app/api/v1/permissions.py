from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin
from app.core import permission_observer
from app.core.config import settings
from app.core.database import get_db
from app.schemas.profile import PermissionRead
from app.services.permission_service import PermissionService

router = APIRouter(prefix="/permissions", tags=["Permissions"])


@router.get("/", response_model=list[PermissionRead])
def list_permissions(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    service = PermissionService(db)
    return service.list()


@router.get("/observed-denials")
def observed_denials(current_user=Depends(require_admin)):
    """S7: quem seria barrado por falta de permissão de módulo (só usuários com perfil). Memória do processo, zera ao reiniciar."""
    return {"enforcing": settings.enforce_module_permissions, **permission_observer.snapshot()}
