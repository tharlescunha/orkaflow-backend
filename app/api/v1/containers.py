"""Containers de execução (modo container): o que está rodando em cada servidor Linux, só leitura para o painel.

Nenhuma rota devolve segredo, comando ou log: só nome, imagem, task, tempo e consumo.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.container import ContainerList
from app.services.container_service import ContainerService

router = APIRouter(prefix="/containers", tags=["Containers"])


@router.get("/", response_model=ContainerList)
def list_containers(
    runner_id: int | None = Query(default=None, gt=0),
    scope: str = Query(default="active", pattern="^(active|removed|all)$"),
    limit: int = Query(default=100, ge=1, le=300),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """`scope`: active (vivos), removed (destruídos, guardados por 7 dias) ou all."""
    return ContainerService(db).list(runner_id=runner_id, scope=scope, limit=limit)
