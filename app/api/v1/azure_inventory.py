"""Azure > Serviços (dez/2026): inventário dos recursos da assinatura com custo mensal estimado. Só administradores.

Somente leitura no Azure. A única escrita é a descrição/responsável de cada recurso, guardada no banco do Regente.
Desligado por padrão (AZURE_INVENTORY_ENABLED).
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import OrkaFlowException
from app.models.azure_resource_note import AzureResourceNote
from app.models.user import User

router = APIRouter(prefix="/azure", tags=["Azure Serviços"])


class AzureInventoryDisabled(OrkaFlowException):
    def __init__(self):
        super().__init__(503, "Azure > Serviços está desligado neste servidor (AZURE_INVENTORY_ENABLED).")


class NotePayload(BaseModel):
    resource_id: str = Field(min_length=1, max_length=500)
    description: str | None = Field(None, max_length=4000)
    owner: str | None = Field(None, max_length=200)


def _ensure_enabled() -> None:
    if not get_settings().azure_inventory_enabled:
        raise AzureInventoryDisabled()


@router.get("/resources")
def list_resources(refresh: bool = False, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Recursos da assinatura, com plano, custo estimado por mês e a descrição digitada na tela."""
    _ensure_enabled()
    from app.azure_inventory import service  # import tardio: só carrega onde o recurso está ligado

    try:
        inventory = service.get_inventory(refresh=refresh)
    except RuntimeError as exc:  # falha do Azure (permissão, limite de pedidos)
        raise OrkaFlowException(502, f"Não consegui ler o Azure: {exc}") from exc

    notes = {n.resource_id.lower(): n for n in db.execute(select(AzureResourceNote)).scalars()}
    items = []
    for base in inventory["items"]:
        note = notes.get((base["id"] or "").lower())
        item = dict(base)  # o cache não pode ser alterado
        item["description"] = note.description if note else None
        item["owner"] = note.owner if note else None
        items.append(item)
    return {
        "items": items,
        "summary": service.summarize(items),
        "usd_brl": get_settings().azure_usd_brl,
        "generated_at": datetime.fromtimestamp(inventory["generated_at"], tz=timezone.utc).isoformat(),
        "estimate": True,
    }


@router.put("/resources/note")
def save_note(payload: NotePayload, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Grava a descrição e o responsável de um recurso (vazio apaga)."""
    _ensure_enabled()
    key = payload.resource_id.strip().lower()
    note = db.execute(select(AzureResourceNote).where(AzureResourceNote.resource_id == key)).scalar_one_or_none()
    if note is None:
        note = AzureResourceNote(resource_id=key)
        db.add(note)
    note.description = (payload.description or "").strip() or None
    note.owner = (payload.owner or "").strip() or None
    note.updated_by = (getattr(user, "email", None) or getattr(user, "username", None) or "")[:200] or None
    note.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"resource_id": key, "description": note.description, "owner": note.owner}


@router.get("/usage")
def resources_usage(refresh: bool = False, _: User = Depends(require_admin)):
    """Uso dos últimos 7 dias dos planos de hospedagem (CPU e memória) e dos bancos (DTU), para o gráfico pequeno da tela."""
    _ensure_enabled()
    from app.azure_inventory import service

    try:
        inventory = service.get_inventory()
        usage = service.get_usage(inventory["items"], refresh=refresh)
    except RuntimeError as exc:
        raise OrkaFlowException(502, f"Não consegui ler o Azure: {exc}") from exc
    return {"usage": usage["usage"], "generated_at": datetime.fromtimestamp(usage["generated_at"], tz=timezone.utc).isoformat()}
