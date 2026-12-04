# app/api/v1/worker_registration.py

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.user import User
from app.schemas.worker import WorkerRegisterRequest, WorkerRegisterResponse
from app.services.worker_service import WorkerService

router = APIRouter(prefix="/worker/registration", tags=["Worker Registration"])


@router.post("/", response_model=WorkerRegisterResponse)
def register_worker(
    payload: WorkerRegisterRequest,
    db: Session = Depends(get_db),
    # O instalador do worker já faz login antes de registrar e manda o Bearer. Sem isso qualquer host da rede podia
    # registrar o nome de uma máquina existente e receber um token novo no lugar dela.
    _admin: User = Depends(require_admin),
):
    service = WorkerService(db)

    # Upsert: procura por uuid/nome; atualiza se existir, senão cria.
    return service.register_runner(payload)
