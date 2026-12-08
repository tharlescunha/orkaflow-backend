"""Consulta da auditoria automática (só administrador). Não existe rota para editar ou apagar."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.schemas.common import OrkaBaseSchema
from app.services import audit_event_service as service

router = APIRouter(prefix="/audit", tags=["Auditoria"], dependencies=[Depends(require_admin)])


class AuditEventRead(OrkaBaseSchema):
    id: int
    created_at: datetime
    user_id: int | None = None
    user_login: str | None = None
    source: str
    token_prefix: str | None = None
    method: str
    path: str
    entity: str | None = None
    entity_id: int | None = None
    entity_label: str | None = None
    action: str | None = None
    status_code: int | None = None
    ip: str | None = None
    user_agent: str | None = None
    detail: str | None = None
    duration_ms: int | None = None


class AuditEventPage(OrkaBaseSchema):
    items: list[AuditEventRead]
    total: int


def _filters(
    user: str | None = Query(None, max_length=100),
    source: str | None = Query(None, pattern="^(painel|token|mcp|login)$"),
    method: str | None = Query(None, pattern="^(POST|PUT|PATCH|DELETE|GET|post|put|patch|delete|get)$"),
    entity: str | None = Query(None, max_length=60),
    entity_id: int | None = Query(None),
    status: str | None = Query(None, pattern="^(ok|erro)$"),
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
    text: str | None = Query(None, max_length=100),
) -> dict:
    return dict(
        user=user, source=source, method=method, entity=entity, entity_id=entity_id,
        status=status, date_from=date_from, date_to=date_to, text=text,
    )


@router.get("/events", response_model=AuditEventPage)
def list_audit_events(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    filters: dict = Depends(_filters),
    db: Session = Depends(get_db),
):
    """Alterações feitas no sistema, da mais recente para a mais antiga, com filtros."""
    items, total = service.list_events(db, skip=skip, limit=limit, **filters)
    return {"items": items, "total": total}


@router.get("/events/export")
def export_audit_events(
    limit: int = Query(5000, ge=1, le=20000),
    filters: dict = Depends(_filters),
    db: Session = Depends(get_db),
):
    """Mesmos filtros da lista, em CSV (separador `;`, abre direto no Excel)."""
    content = "﻿" + service.export_csv(db, limit=limit, **filters)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="auditoria.csv"'},
    )
