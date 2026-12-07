# app/api/v1/worker_heartbeat.py

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.worker import (
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerRotateTokenRequest,
    WorkerRotateTokenResponse,
)
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/heartbeat", tags=["Worker Heartbeat"])


@router.post("/", response_model=WorkerHeartbeatResponse)
def worker_heartbeat(payload: WorkerHeartbeatRequest, db: Session = Depends(get_db)):
    from app.core.db_retry import retry_on_deadlock

    service = WorkerService(db)
    return retry_on_deadlock(lambda: service.heartbeat(payload), on_retry=db.rollback)


@router.post("/rotate-token", response_model=WorkerRotateTokenResponse)
def worker_rotate_token(payload: WorkerRotateTokenRequest, db: Session = Depends(get_db)):
    """Troca do token da máquina pedida pelo painel: o token antigo vale até o worker usar o novo."""
    service = WorkerService(db)
    return service.rotate_runner_token(payload)
