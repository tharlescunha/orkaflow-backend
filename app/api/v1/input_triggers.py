from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.config import get_settings
from app.core.database import get_db
from app.models.user import User
from app.schemas.input_trigger import (
    InputTriggerCreate,
    InputTriggerRead,
    InputTriggerStatus,
    InputTriggerTestResult,
    InputTriggerUpdate,
)
from app.services.audit_log_service import record_safely
from app.services.graph_client import GraphClient
from app.services.input_trigger_service import InputTriggerService

router = APIRouter(prefix="/input-triggers", tags=["Input Triggers"])


def build_graph() -> GraphClient:
    s = get_settings()
    return GraphClient(s.graph_tenant_id, s.graph_client_id, s.graph_client_secret)


@router.get("/status", response_model=InputTriggerStatus)
def trigger_status(_admin: User = Depends(require_admin)):
    """Diz se o servidor já tem o acesso ao Microsoft Graph configurado (variáveis GRAPH_*)."""
    s = get_settings()
    return {"graph_configured": build_graph().configured, "poll_seconds": s.graph_poll_seconds}


@router.get("", response_model=list[InputTriggerRead])
def list_triggers(
    automation_id: int | None = Query(default=None), db: Session = Depends(get_db), _admin: User = Depends(require_admin)
):
    return InputTriggerService(db).list(automation_id)


@router.post("", response_model=InputTriggerRead, status_code=status.HTTP_201_CREATED)
def create_trigger(payload: InputTriggerCreate, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    """Cria o gatilho: e-mail novo na caixa ou arquivo novo na pasta vira item da fila da automação e dispara uma task."""
    trigger = InputTriggerService(db).create(payload.model_dump(), created_by=current_user.id)
    record_safely(
        db, entity_name="input_trigger", entity_id=trigger.id, action="create", actor_user_id=current_user.id,
        description=f"Gatilho de entrada criado ({trigger.kind}) na automação {trigger.automation_id}.",
    )
    return trigger


@router.patch("/{trigger_id}", response_model=InputTriggerRead)
def update_trigger(
    trigger_id: int, payload: InputTriggerUpdate, db: Session = Depends(get_db), current_user: User = Depends(require_admin)
):
    trigger = InputTriggerService(db).update(trigger_id, payload.model_dump(exclude_unset=True))
    record_safely(
        db, entity_name="input_trigger", entity_id=trigger_id, action="update", actor_user_id=current_user.id,
        description="Gatilho de entrada alterado.",
    )
    return trigger


@router.delete("/{trigger_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_trigger(trigger_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    InputTriggerService(db).delete(trigger_id)
    record_safely(
        db, entity_name="input_trigger", entity_id=trigger_id, action="delete", actor_user_id=current_user.id,
        description="Gatilho de entrada apagado.",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{trigger_id}/test", response_model=InputTriggerTestResult)
def test_trigger(trigger_id: int, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Lê as últimas 24 h do local vigiado, sem enfileirar nada: serve para validar a permissão dada pela TI."""
    return InputTriggerService(db).test(build_graph(), trigger_id)
