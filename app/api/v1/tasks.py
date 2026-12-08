from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.domain.enums import TaskStatus
from app.models.user import User
from app.schemas.task import (
    TaskActionResponse,
    TaskAttachmentListResponse,
    TaskCreate,
    TaskFilterOptionsResponse,
    TaskItemsResponse,
    TaskListResponse,
    TaskManualCreateResponse,
    TaskParameterListResponse,
    TaskRead,
    TaskStepsResponse,
)
from app.services.task_report_service import TaskReportService
from app.services.task_service import TaskService

router = APIRouter(prefix="/tasks", tags=["Tasks"])


def get_task_service(db: Session = Depends(get_db)) -> TaskService:
    return TaskService(db)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@router.get("/filter-options", response_model=TaskFilterOptionsResponse)
def get_task_filter_options(
    service: TaskService = Depends(get_task_service),
):
    return service.get_filter_options()


@router.get("/", response_model=TaskListResponse)
def list_tasks(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    status_filter: TaskStatus | None = Query(None, alias="status"),
    statuses: list[TaskStatus] | None = Query(None),
    automation_id: int | None = Query(None),
    automation_ids: list[int] | None = Query(None),
    runner_id: int | None = Query(None),
    runner_ids: list[int] | None = Query(None),
    created_by: int | None = Query(None),
    is_test: bool | None = Query(None, description="false = só tasks reais; true = só testes; vazio = todas"),
    created_from: datetime | None = Query(
        None, description="Só tasks criadas a partir deste instante (ISO 8601; sem fuso = UTC)"
    ),
    created_to: datetime | None = Query(
        None, description="Só tasks criadas até este instante (ISO 8601; sem fuso = UTC)"
    ),
    service: TaskService = Depends(get_task_service),
):
    final_statuses = statuses
    if final_statuses is None and status_filter is not None:
        final_statuses = [status_filter]

    final_automation_ids = automation_ids
    if final_automation_ids is None and automation_id is not None:
        final_automation_ids = [automation_id]

    final_runner_ids = runner_ids
    if final_runner_ids is None and runner_id is not None:
        final_runner_ids = [runner_id]

    items, total = service.list_tasks(
        skip=skip,
        limit=limit,
        statuses=final_statuses,
        automation_ids=final_automation_ids,
        runner_ids=final_runner_ids,
        created_by=created_by,
        is_test=is_test,
        created_from=_as_utc(created_from),
        created_to=_as_utc(created_to),
    )
    return TaskListResponse(items=items, total=total)


@router.get("/{task_id}", response_model=TaskRead)
def get_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
):
    return service.get_task(task_id)


@router.post(
    "/",
    response_model=TaskManualCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_task(
    payload: TaskCreate,
    service: TaskService = Depends(get_task_service),
    current_user: User = Depends(get_current_user),
):
    # "Criado por" na tela da task: quem disparou pelo painel ou pela API.
    task = service.create_manual_task(payload=payload, created_by=current_user.id)
    return TaskManualCreateResponse(
        message="Task criada com sucesso.",
        task=task,
    )


@router.get("/{task_id}/parameters", response_model=TaskParameterListResponse)
def list_task_parameters(
    task_id: int,
    service: TaskService = Depends(get_task_service),
):
    items = service.get_task_parameters(task_id)
    return TaskParameterListResponse(items=items, total=len(items))


@router.post("/{task_id}/request-stop", response_model=TaskActionResponse)
def request_stop(
    task_id: int,
    service: TaskService = Depends(get_task_service),
):
    task = service.request_stop(task_id)
    return TaskActionResponse(
        message="Solicitação de parada registrada com sucesso.",
        task_id=task.id,
        status=task.status,
    )


@router.get("/{task_id}/items", response_model=TaskItemsResponse)
def list_task_items(
    task_id: int,
    status: str | None = Query(default=None, description="success, business_error ou system_error"),
    limit: int = Query(default=200, ge=1, le=1000),
    service: TaskService = Depends(get_task_service),
):
    return service.list_task_items(task_id, status=status, limit=limit)


@router.get("/{task_id}/steps", response_model=TaskStepsResponse)
def list_task_steps(task_id: int, db: Session = Depends(get_db)):
    """Passos da execução (maestro.step) com início, fim e duração de cada um. Task sem passos devolve lista vazia."""
    return TaskReportService(db).steps(task_id)


@router.get("/{task_id}/report.xlsx")
def download_task_report(task_id: int, db: Session = Depends(get_db)):
    """Relatório da execução em Excel: resumo, passos, itens e logs (até 5000 linhas por aba)."""
    content, filename = TaskReportService(db).build_xlsx(task_id)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "no-store"},
    )


@router.get("/{task_id}/attachments", response_model=TaskAttachmentListResponse)
def list_task_attachments(task_id: int, service: TaskService = Depends(get_task_service)):
    items, total = service.list_task_attachments(task_id)
    return TaskAttachmentListResponse(items=items, total=total)


@router.get("/{task_id}/attachments/{attachment_id}/download")
def download_task_attachment(task_id: int, attachment_id: int, service: TaskService = Depends(get_task_service)):
    attachment = service.get_task_attachment(task_id, attachment_id)
    safe_name = quote(attachment.filename)
    return Response(
        content=attachment.content,
        media_type=attachment.content_type or "application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
    )


@router.post("/{task_id}/force-stop", response_model=TaskActionResponse)
def force_stop(
    task_id: int,
    service: TaskService = Depends(get_task_service),
):
    task = service.force_stop(task_id)
    return TaskActionResponse(
        message="Parada forçada aplicada com sucesso.",
        task_id=task.id,
        status=task.status,
    )


@router.post("/{task_id}/cancel", response_model=TaskActionResponse)
def cancel_task(
    task_id: int,
    service: TaskService = Depends(get_task_service),
):
    task = service.cancel_task(task_id)
    return TaskActionResponse(
        message="Task cancelada com sucesso.",
        task_id=task.id,
        status=task.status,
    )
