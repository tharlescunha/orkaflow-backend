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
    """Limpa a imagem dos erros com mais de `days` dias (o texto do erro fica). Em lotes de 200, até `max_batches`."""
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
