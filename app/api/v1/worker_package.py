"""Rotas do pacote do worker: a máquina pede o código ao Regente (sem Git, sem token de Git, sem GitHub)."""
from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.worker_parameter import WorkerParameterRequest
from app.services.worker_package_service import WorkerPackageService, _sha256
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/package", tags=["Worker Package"])


class WorkerPackageInfo(BaseModel):
    commit: str
    sha256: str
    size_bytes: int


@router.post("/info", response_model=WorkerPackageInfo)
def package_info(payload: WorkerParameterRequest, db: Session = Depends(get_db)):
    """Commit publicado, tamanho e sha256 do pacote. 404 se a entrega está desligada ou não há commit verificado."""
    WorkerService(db)._authenticate_runner(payload.uuid, payload.token)
    return WorkerPackageService(db).info()


@router.post("/download")
def package_download(payload: WorkerParameterRequest, db: Session = Depends(get_db)):
    """O .zip do worker no commit publicado (sem a pasta .git). Confira o sha256 do `info` antes de usar."""
    WorkerService(db)._authenticate_runner(payload.uuid, payload.token)
    commit, path = WorkerPackageService(db).package_path()
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"worker-{commit[:12]}.zip",
        headers={"X-Worker-Commit": commit, "X-Package-Sha256": _sha256(path)},
    )
