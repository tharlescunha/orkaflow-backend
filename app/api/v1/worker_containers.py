from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.container import (
    WorkerContainerFrame,
    WorkerContainerFrameResponse,
    WorkerContainerReport,
    WorkerContainerReportResponse,
    WorkerImagesReport,
    WorkerImagesReportResponse,
)
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/containers", tags=["Worker Containers"])


@router.post("/report", response_model=WorkerContainerReportResponse)
def report(payload: WorkerContainerReport, db: Session = Depends(get_db)):
    """O worker informa os containers vivos deste runner (e os destruídos desde o último aviso)."""
    return WorkerService(db).report_containers(payload)


@router.post("/frame", response_model=WorkerContainerFrameResponse)
def frame(payload: WorkerContainerFrame, db: Session = Depends(get_db)):
    """O worker manda o último quadro (tela) do robô de um container vivo."""
    return WorkerService(db).store_container_frame(payload)


@router.post("/images", response_model=WorkerImagesReportResponse)
def images(payload: WorkerImagesReport, db: Session = Depends(get_db)):
    """O worker informa as imagens de robô que tem; a resposta traz as que o painel pediu para apagar."""
    return WorkerService(db).report_container_images(payload)
