from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.queue import QueueEnqueueRequest, QueueBulkResponse, QueueEnqueueResponse, QueueItemRead, QueueListResponse
from app.services.queue_service import QueueService

router = APIRouter(prefix="/automations/{automation_id}/queue", tags=["Queue"])


@router.post("", response_model=QueueEnqueueResponse, status_code=status.HTTP_201_CREATED)
def enqueue_items(automation_id: int, payload: QueueEnqueueRequest, db: Session = Depends(get_db)):
    """Coloca itens na fila de entrada da automação (até 1000 por chamada). `ref` repetido entre os pendentes é ignorado."""
    return QueueService(db).enqueue(automation_id, payload.items)


@router.get("", response_model=QueueListResponse)
def list_queue(
    automation_id: int,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=200, ge=1, le=1000),
    ref: str | None = Query(default=None, max_length=200, description="Busca por trecho da referência"),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    db: Session = Depends(get_db),
):
    return QueueService(db).list_items(automation_id, status=status_filter, limit=limit, ref=ref, offset=offset)


@router.post("/retry-errors", response_model=QueueBulkResponse)
def retry_all_errors(automation_id: int, db: Session = Depends(get_db)):
    """Recoloca na fila todos os itens com erro da automação (até 5000 por chamada)."""
    return QueueService(db).retry_errors(automation_id)


@router.post("/cancel-pending", response_model=QueueBulkResponse)
def cancel_all_pending(automation_id: int, db: Session = Depends(get_db)):
    """Retira da fila todos os itens pendentes da automação (viram `canceled`)."""
    return QueueService(db).cancel_pending(automation_id)


@router.delete("/{item_id}", response_model=QueueItemRead)
def cancel_item(automation_id: int, item_id: int, db: Session = Depends(get_db)):
    """Retira da fila um item ainda pendente (vira `canceled`; não apaga)."""
    return QueueService(db).cancel(automation_id, item_id)


@router.post("/{item_id}/retry", response_model=QueueItemRead)
def retry_item(automation_id: int, item_id: int, db: Session = Depends(get_db)):
    """Recoloca na fila um item com erro ou cancelado."""
    return QueueService(db).retry(automation_id, item_id)
