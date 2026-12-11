from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.container import WorkerContainerReport, WorkerContainerReportResponse
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/containers", tags=["Worker Containers"])


@router.post("/report", response_model=WorkerContainerReportResponse)
def report(payload: WorkerContainerReport, db: Session = Depends(get_db)):
    """O worker informa os containers vivos deste runner (e os destruídos desde o último aviso)."""
    return WorkerService(db).report_containers(payload)
