from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.credential_pool import (
    WorkerPoolAcquireRequest,
    WorkerPoolAcquireResponse,
    WorkerPoolTaskRequest,
    WorkerPoolTaskResponse,
)
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/credential-pools", tags=["Worker Credential Pools"])


@router.post("/acquire", response_model=WorkerPoolAcquireResponse)
def acquire(payload: WorkerPoolAcquireRequest, db: Session = Depends(get_db)):
    """Pede uma credencial livre do pool. `found=false` = nenhum usuário livre agora (tentar de novo depois)."""
    return WorkerService(db).acquire_pool_credential(payload)


@router.post("/tasks/{task_id}/renew", response_model=WorkerPoolTaskResponse)
def renew(task_id: int, payload: WorkerPoolTaskRequest, db: Session = Depends(get_db)):
    """Progresso real da task: estende o prazo da posse."""
    return WorkerService(db).renew_pool_leases(task_id, payload)


@router.post("/tasks/{task_id}/released", response_model=WorkerPoolTaskResponse)
def released(task_id: int, payload: WorkerPoolTaskRequest, db: Session = Depends(get_db)):
    """O worker confirma que o container da task foi destruído: o usuário volta a ficar livre."""
    return WorkerService(db).confirm_pool_release(task_id, payload)
