"""Containers de execução (modo container): o que está rodando em cada servidor Linux, só leitura para o painel.

Nenhuma rota devolve segredo, comando ou log: só nome, imagem, task, tempo e consumo.
"""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_permission
from app.core.database import get_db
from app.core.exceptions import NotFoundException, ValidationException
from app.models.user import User
from app.schemas.container import ContainerImageList, ContainerImageRemoveResult, ContainerList, ContainerStopResult
from app.services.audit_log_service import record_safely
from app.services.container_service import ContainerService, effective_state
from app.services.task_service import TaskService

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


@router.get("/images", response_model=ContainerImageList)
def list_images(
    runner_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Imagens de robô já montadas nos servidores (uma por versão/commit)."""
    return ContainerService(db).list_images(runner_id=runner_id)


@router.delete("/images/{image_id}", response_model=ContainerImageRemoveResult)
def remove_image(
    image_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("tasks", "edit")),
):
    """Pede a remoção da imagem: o worker a apaga no próximo aviso (até ~1 min) e nunca apaga uma em uso."""
    service = ContainerService(db)
    row = service.get_image(image_id)
    if row is None:
        raise NotFoundException("Imagem não encontrada.")
    if row.in_use:
        raise ValidationException("A imagem está em uso por um container. Espere ele terminar.")
    if row.remove_requested:
        return ContainerImageRemoveResult(requested=False, message="A remoção já foi solicitada.")
    row.remove_requested = True
    db.commit()
    record_safely(
        db, entity_name="container_image", entity_id=row.id, action="remove", actor_user_id=current_user.id,
        description=f"Remoção da imagem '{row.tag}' solicitada.",
    )
    return ContainerImageRemoveResult(requested=True, message="Remoção solicitada: o worker apaga a imagem em instantes.")


@router.get("/{container_id}/screen")
def container_screen(
    container_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Último quadro (tela) do robô deste container."""
    service = ContainerService(db)
    row = service.get(container_id)
    if row is None or row.state == "removed":
        raise NotFoundException("Container não encontrado.")
    frame = service.get_frame(container_id)
    if frame is None:
        raise NotFoundException("Este container ainda não enviou tela.")
    data = frame.image.tobytes() if isinstance(frame.image, memoryview) else bytes(frame.image)
    return Response(content=data, media_type=frame.content_type, headers={"Cache-Control": "no-store"})


@router.post("/{container_id}/stop", response_model=ContainerStopResult)
def stop_container(
    container_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("tasks", "edit")),
):
    """Pede a parada do container: é a parada normal da task dele (o worker a respeita, destrói o container e
    libera o usuário do pool). Não mata nada à força e não toca em container sem task viva."""
    service = ContainerService(db)
    row = service.get(container_id)
    if row is None:
        raise NotFoundException("Container não encontrado.")
    task_status = service.task_status(row)
    effective = effective_state(row, task_status, datetime.now(UTC))
    if effective == "removed":
        raise ValidationException("O container já foi destruído.")
    if effective == "orphan" or row.task_id is None:
        raise ValidationException(
            "Este container não tem task em execução para parar. O worker o destrói na próxima partida."
        )
    if effective == "stopping":
        return ContainerStopResult(requested=False, message="A parada já foi solicitada.", task_id=row.task_id)

    task = TaskService(db).request_stop(row.task_id)
    record_safely(
        db, entity_name="container", entity_id=row.id, action="stop", actor_user_id=current_user.id,
        description=f"Parada do container '{row.name}' solicitada (task #{row.task_id}).",
    )
    return ContainerStopResult(
        requested=True, message="Parada solicitada: o worker encerra a task e destrói o container.", task_id=task.id
    )
