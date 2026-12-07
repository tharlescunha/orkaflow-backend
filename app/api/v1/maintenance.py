from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.user import User
from app.schemas.common import OrkaBaseSchema
from app.services import maintenance_service
from app.services.audit_log_service import record_safely

router = APIRouter(prefix="/maintenance", tags=["Maintenance"], dependencies=[Depends(require_admin)])


class ScreenshotPreviewRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    prints_to_clear: int
    more_than_limit: bool


class ScreenshotClearRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    cleared: int
    batches: int
    finished: bool


class TaskLogsPreviewRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    tasks_with_old_logs: int


class TaskLogsPurgeRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    tasks_cleaned: int
    rows_deleted: int
    batches: int
    finished: bool


@router.get("/task-logs/preview", response_model=TaskLogsPreviewRead)
def preview_task_logs(
    days: int = Query(maintenance_service.MIN_LOG_RETENTION_DAYS, ge=1, le=3650), db: Session = Depends(get_db)
):
    """Quantas tasks terminadas há mais de `days` dias ainda têm logs. Só conta; não altera nada."""
    try:
        return maintenance_service.preview_old_task_logs(db, days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/task-logs/purge", response_model=TaskLogsPurgeRead)
def purge_task_logs(
    days: int = Query(maintenance_service.MIN_LOG_RETENTION_DAYS, ge=1, le=3650),
    max_batches: int = Query(maintenance_service.DEFAULT_MAX_BATCHES, ge=1, le=maintenance_service.HARD_MAX_BATCHES),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Apaga os logs das tasks terminadas há mais de `days` dias (mínimo 30). A task e o erro ficam. Não tem volta."""
    try:
        result = maintenance_service.purge_old_task_logs(db, days, max_batches=max_batches)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_safely(
        db,
        entity_name="task_log",
        action="purge_task_logs",
        actor_user_id=current_user.id,
        description=f"Logs de tasks com mais de {days} dias apagados: {result['rows_deleted']} linhas de {result['tasks_cleaned']} tasks.",
        metadata={"days": days, "rows_deleted": result["rows_deleted"], "tasks_cleaned": result["tasks_cleaned"], "finished": result["finished"]},
    )
    return result


class AttachmentsPreviewRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    attachments: int
    megabytes: float


class AttachmentsPurgeRead(OrkaBaseSchema):
    retention_days: int
    cutoff: datetime
    deleted: int
    megabytes: float
    batches: int
    finished: bool


@router.get("/attachments/preview", response_model=AttachmentsPreviewRead)
def preview_attachments(
    days: int = Query(maintenance_service.MIN_LOG_RETENTION_DAYS, ge=1, le=3650), db: Session = Depends(get_db)
):
    """Quantos anexos de tasks terminadas há mais de `days` dias seriam apagados (e quantos MB). Só conta."""
    try:
        return maintenance_service.preview_old_attachments(db, days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attachments/purge", response_model=AttachmentsPurgeRead)
def purge_attachments(
    days: int = Query(maintenance_service.MIN_LOG_RETENTION_DAYS, ge=1, le=3650),
    max_batches: int = Query(maintenance_service.DEFAULT_MAX_BATCHES, ge=1, le=maintenance_service.HARD_MAX_BATCHES),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Apaga os anexos de tasks terminadas há mais de `days` dias (mínimo 30). A task e os logs ficam. Não tem volta."""
    try:
        result = maintenance_service.purge_old_attachments(db, days, max_batches=max_batches)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_safely(
        db,
        entity_name="task_attachment",
        action="purge_attachments",
        actor_user_id=current_user.id,
        description=f"Anexos de tasks com mais de {days} dias apagados: {result['deleted']} arquivos ({result['megabytes']} MB).",
        metadata={"days": days, "deleted": result["deleted"], "megabytes": result["megabytes"], "finished": result["finished"]},
    )
    return result


@router.get("/screenshots/preview", response_model=ScreenshotPreviewRead)
def preview_screenshots(days: int = Query(3, ge=1, le=3650), db: Session = Depends(get_db)):
    """Quantos prints de erro com mais de `days` dias seriam limpos. Só conta; não altera nada."""
    return maintenance_service.preview_old_screenshots(db, days)


@router.post("/screenshots/clear", response_model=ScreenshotClearRead)
def clear_screenshots(
    days: int = Query(3, ge=1, le=3650),
    max_batches: int = Query(maintenance_service.DEFAULT_MAX_BATCHES, ge=1, le=maintenance_service.HARD_MAX_BATCHES),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Limpa a imagem dos erros com mais de `days` dias (o texto do erro fica). Em lotes de 50, até `max_batches`."""
    try:
        result = maintenance_service.clear_old_screenshots(db, days, max_batches=max_batches)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_safely(
        db,
        entity_name="task_error",
        action="clear_screenshots",
        actor_user_id=current_user.id,
        description=f"Prints de erro com mais de {days} dias limpos: {result['cleared']}.",
        metadata={"days": days, "cleared": result["cleared"], "batches": result["batches"], "finished": result["finished"]},
    )
    return result
