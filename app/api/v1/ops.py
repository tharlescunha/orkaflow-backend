"""Operação do orquestrador: serviços em segundo plano, proteções automáticas, erros agrupados e saúde das máquinas."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.core.exceptions import ValidationException
from app.models.automation import Automation
from app.models.task import Task
from app.models.task_error import TaskError
from app.models.user import User
from app.services import audit_event_service, background_state_service, runner_health_service
from app.services.audit_log_service import record_safely
from app.services.auto_protection_service import AutoProtectionService, breaker_enabled, quarantine_enabled

router = APIRouter(prefix="/ops", tags=["Operação"])

_SIGNATURE_NOISE = (
    (re.compile(r"0x[0-9a-fA-F]+"), "#"),
    (re.compile(r"[A-Za-z]:\\[^\s'\"]+"), "<caminho>"),
    (re.compile(r"/[\w.\-/]{6,}"), "<caminho>"),
    (re.compile(r"\d+"), "#"),
    (re.compile(r"\s+"), " "),
)
MAX_ERROR_ROWS = 3000


def error_signature(error_type: str | None, message: str | None) -> str:
    """Assinatura do erro: o tipo e a mensagem sem números, caminhos e endereços (mesma falha, mesma assinatura)."""
    text = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    for pattern, repl in _SIGNATURE_NOISE:
        text = pattern.sub(repl, text)
    return f"{(error_type or 'Erro').strip()}: {text.strip()[:160]}"


@router.get("/status")
def ops_status(db: Session = Depends(get_db)):
    """Serviços em segundo plano (batimento gravado no banco), versão do banco e proteções automáticas."""
    heartbeats = background_state_service.read_heartbeats(db)
    return {
        "background": heartbeats,
        "schema": background_state_service.schema_status(db),
        "audit": audit_event_service.stats(),
        "protections": {
            "breaker_enabled": breaker_enabled(),
            "quarantine_enabled": quarantine_enabled(),
            "open": AutoProtectionService(db).list(),
        },
    }


@router.get("/protections")
def list_protections(db: Session = Depends(get_db)):
    """Disjuntores de automação e máquinas em quarentena que o sistema abriu sozinho."""
    return {
        "breaker_enabled": breaker_enabled(),
        "quarantine_enabled": quarantine_enabled(),
        "items": AutoProtectionService(db).list(),
    }


@router.post("/protections/{kind}/{target_id}/release")
def release_protection(
    kind: str,
    target_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Libera na hora um disjuntor (kind=breaker, id da automação) ou uma quarentena (kind=quarantine, id da máquina)."""
    if kind not in ("breaker", "quarantine"):
        raise ValidationException("kind deve ser breaker ou quarantine.")
    result = AutoProtectionService(db).release(kind, target_id)
    if result.get("released"):
        record_safely(
            db,
            entity_name="auto_protection",
            action=f"release_{kind}",
            entity_id=target_id,
            actor_user_id=current_user.id,
            description=f"Proteção automática liberada manualmente ({kind} #{target_id}).",
        )
    return result


@router.get("/errors/grouped")
def grouped_errors(
    days: int = Query(7, ge=1, le=30),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Erros dos últimos dias agrupados por assinatura (tipo + mensagem sem números/caminhos): o que mais se repete primeiro."""
    since = datetime.now(UTC) - timedelta(days=days)
    rows = db.execute(
        select(TaskError.id, TaskError.task_id, TaskError.error_type, TaskError.message, TaskError.created_at, Task.automation_id)
        .join(Task, Task.id == TaskError.task_id)
        .where(TaskError.created_at >= since)
        .order_by(TaskError.id.desc())
        .limit(MAX_ERROR_ROWS)
    ).all()
    groups: dict[str, dict] = {}
    tasks_by: dict[str, set] = defaultdict(set)
    autos_by: dict[str, set] = defaultdict(set)
    for row in rows:
        sig = error_signature(row.error_type, row.message)
        g = groups.get(sig)
        if g is None:
            g = groups[sig] = {
                "signature": sig,
                "error_type": row.error_type,
                "count": 0,
                "last_at": row.created_at,
                "last_task_id": row.task_id,
                "sample": (row.message or "")[:300],
            }
        g["count"] += 1
        tasks_by[sig].add(row.task_id)
        if row.automation_id:
            autos_by[sig].add(row.automation_id)
    names = {}
    wanted = {a for s in autos_by.values() for a in s}
    if wanted:
        for a in db.scalars(select(Automation).where(Automation.id.in_(wanted))).all():
            names[a.id] = a.label or a.name
    out = []
    for sig, g in groups.items():
        g["tasks"] = len(tasks_by[sig])
        g["automations"] = sorted(names.get(a, f"#{a}") for a in autos_by[sig])[:5]
        out.append(g)
    out.sort(key=lambda g: str(g["last_at"]), reverse=True)
    out.sort(key=lambda g: g["count"], reverse=True)  # estável: empate fica com o mais recente primeiro
    return {"days": days, "truncated": len(rows) >= MAX_ERROR_ROWS, "groups": out[:limit]}


@router.get("/runner-health")
def runner_health(db: Session = Depends(get_db)):
    """Disco livre, chaves opcionais ligadas e início do worker de cada máquina (do último batimento que informou)."""
    return {"items": runner_health_service.read_all(db)}
