# app/api/v1/worker_tasks.py

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.db_retry import run_with_retry
from app.schemas.env_variable import WorkerTaskEnvResponse
from app.schemas.task import TaskRead
from app.schemas.worker import (
    WorkerTaskActiveListRequest,
    WorkerTaskActiveListResponse,
    WorkerTaskClaimRequest,
    WorkerTaskClaimResponse,
    WorkerCredentialAlertRequest,
    WorkerCredentialAlertResponse,
    WorkerTaskFinishRequest,
    WorkerTaskNextRequest,
    WorkerTaskAttachmentCreate,
    WorkerTaskItemsCreate,
    WorkerTaskItemsResponse,
    WorkerTaskAttachmentResponse,
    WorkerTaskProgressRequest,
    WorkerTaskProgressResponse,
    WorkerTaskNextResponse,
    WorkerTaskReleaseStartupLocksRequest,
    WorkerTaskReleaseStartupLocksResponse,
    WorkerTaskStatusCheckRequest,
    WorkerTaskStatusCheckResponse,
    WorkerTaskStatusUpdateRequest,
)
from app.schemas.queue import WorkerQueueClaimRequest, WorkerQueueClaimResponse
from app.core.config import get_settings
from app.services.long_poll import next_with_wait
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/tasks", tags=["Worker Tasks"])


@router.post("/next", response_model=WorkerTaskNextResponse)
def get_next_task(payload: WorkerTaskNextRequest, db: Session = Depends(get_db)):
    service = WorkerService(db)
    settings = get_settings()
    if not payload.wait_seconds or settings.long_poll_max_seconds <= 0:
        return service.get_next_task(payload)
    def fetch():
        result = service.get_next_task(payload)
        db.commit()  # encerra a transacao: a conexao volta ao pool enquanto a requisicao espera
        return result

    return next_with_wait(
        fetch,
        payload.wait_seconds,
        settings.long_poll_max_seconds,
        settings.long_poll_max_waiters,
    )


@router.post("/active", response_model=WorkerTaskActiveListResponse)
def list_active_tasks(payload: WorkerTaskActiveListRequest, db: Session = Depends(get_db)):
    service = WorkerService(db)
    return service.list_active_tasks(payload)


@router.post("/release-startup-locks", response_model=WorkerTaskReleaseStartupLocksResponse)
def release_startup_locks(
    payload: WorkerTaskReleaseStartupLocksRequest,
    db: Session = Depends(get_db),
):
    service = WorkerService(db)
    return service.release_startup_locks(payload)


@router.post("/{task_id}/claim", response_model=WorkerTaskClaimResponse)
def claim_task(task_id: int, payload: WorkerTaskClaimRequest, db: Session = Depends(get_db)):
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.claim_task(task_id, payload))


@router.post("/{task_id}/status", response_model=WorkerTaskStatusCheckResponse)
def check_task_status(
    task_id: int,
    payload: WorkerTaskStatusCheckRequest,
    db: Session = Depends(get_db),
):
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.check_task_status(task_id, payload))


@router.post("/{task_id}/env", response_model=WorkerTaskEnvResponse)
def get_task_env(
    task_id: int,
    payload: WorkerTaskStatusCheckRequest,
    db: Session = Depends(get_db),
):
    """Variáveis de ambiente finais da task (herança aplicada) para o worker injetar no robô."""
    service = WorkerService(db)
    return service.resolve_task_env(task_id, payload)


@router.patch("/{task_id}/status", response_model=TaskRead)
def update_task_status(
    task_id: int,
    payload: WorkerTaskStatusUpdateRequest,
    db: Session = Depends(get_db),
):
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.update_task_status(task_id, payload))


@router.post("/{task_id}/finish", response_model=TaskRead)
def finish_task(
    task_id: int,
    payload: WorkerTaskFinishRequest,
    db: Session = Depends(get_db),
):
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.finish_task(task_id, payload))


@router.post("/{task_id}/progress", response_model=WorkerTaskProgressResponse)
def update_task_progress(task_id: int, payload: WorkerTaskProgressRequest, db: Session = Depends(get_db)):
    """Etapa atual do robô (maestro.step): aparece na lista e no detalhe da task."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.update_task_progress(task_id, payload))


@router.post("/{task_id}/attachments", response_model=WorkerTaskAttachmentResponse)
def create_task_attachment(task_id: int, payload: WorkerTaskAttachmentCreate, db: Session = Depends(get_db)):
    """Arquivo anexado pelo robô (maestro.attach): aparece no detalhe da task para download."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.create_task_attachment(task_id, payload))


@router.post("/{task_id}/items", response_model=WorkerTaskItemsResponse)
def create_task_items(task_id: int, payload: WorkerTaskItemsCreate, db: Session = Depends(get_db)):
    """Itens reportados pelo robô (maestro.item), em lote: cada um com o resultado (sucesso, erro de negócio ou de aplicação)."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.create_task_items(task_id, payload))


@router.post("/{task_id}/queue/claim", response_model=WorkerQueueClaimResponse)
def claim_queue_items(task_id: int, payload: WorkerQueueClaimRequest, db: Session = Depends(get_db)):
    """Reserva para a task itens pendentes da fila de entrada da automação (até 200). Sem fila, devolve lista vazia."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.claim_queue_items(task_id, payload))


@router.post("/{task_id}/credential-alert", response_model=WorkerCredentialAlertResponse)
def report_credential_alert(task_id: int, payload: WorkerCredentialAlertRequest, db: Session = Depends(get_db)):
    """Robô avisou que a credencial não serve mais (senha expirada, incorreta ou usuário bloqueado)."""
    service = WorkerService(db)
    return run_with_retry(db, lambda: service.report_credential_alert(task_id, payload))
