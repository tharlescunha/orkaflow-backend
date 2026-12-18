from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.db_retry import run_with_retry
from app.schemas.worker import (
    WorkerTaskLogBatchCreate,
    WorkerTaskLogBatchResponse,
    WorkerTaskLogCreate,
    WorkerTaskLogResponse,
)
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/tasks", tags=["Worker Logs"])


@router.post("/{task_id}/logs", response_model=WorkerTaskLogResponse)
def create_worker_task_log(
    task_id: int,
    payload: WorkerTaskLogCreate,
    db: Session = Depends(get_db),
):
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.create_task_log(task_id, payload))


@router.post("/{task_id}/logs/batch", response_model=WorkerTaskLogBatchResponse)
def create_worker_task_logs_batch(
    task_id: int,
    payload: WorkerTaskLogBatchCreate,
    db: Session = Depends(get_db),
):
    """Várias linhas de log numa chamada só (até 500)."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.create_task_logs_batch(task_id, payload))
