"""Auditoria automática de alterações (tabela audit_events).

Grava uma linha por requisição que ALTERA dados (POST/PUT/PATCH/DELETE) feita por usuário logado (painel, token de
integração ou ferramenta MCP), mais as tentativas de login e as consultas sigilosas (revelar senha, token da máquina,
parâmetros de task, exportar a própria auditoria). Leituras comuns (GET) não entram. Rotas das máquinas (/worker) e
/health ficam de fora (volume enorme, e o que importa delas já está nos logs da task).

Nunca atrapalha a operação: a gravação roda em segundo plano, em sessão própria, e qualquer falha só vai para o log.
Se a tabela ainda não existe (migração pendente), a gravação se desliga por 5 minutos em vez de falhar a cada chamada.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.audit_event import AuditEvent

logger = logging.getLogger("orkaflow.audit")

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SKIP_PREFIXES = ("/worker", "/health")
LOGIN_PATHS = ("/auth/login", "/auth/microsoft")
MAX_DETAIL_CHARS = 2000
MAX_BODY_BYTES = 65536
SENSITIVE_KEY = re.compile(
    r"pass|senha|secret|token|key|value|valor|credential|authorization|cookie|private|pwd|content_base64|image_base64",
    re.IGNORECASE,
)

_state_lock = threading.Lock()
_disabled_until = 0.0
_last_warning = 0.0


def enabled() -> bool:
    return bool(settings.audit_events_enabled)


def relative_path(path: str) -> str:
    prefix = (settings.api_prefix or "").rstrip("/")
    return path[len(prefix):] if prefix and path.startswith(prefix) else path


def is_sensitive_read(path: str) -> bool:
    """Consultas (GET) que entregam segredo ou dado sigiloso: quem olhou também fica registrado."""
    rel = relative_path(path).rstrip("/")
    return (
        rel.endswith("/reveal")
        or "token-rotation" in rel
        or (rel.startswith("/tasks/") and rel.endswith("/parameters"))
        or rel.startswith("/audit/events/export")
    )


def should_audit(method: str, path: str) -> bool:
    if not enabled():
        return False
    rel = relative_path(path)
    if rel.startswith(SKIP_PREFIXES):
        return False
    if method.upper() in WRITE_METHODS:
        return True
    return method.upper() == "GET" and is_sensitive_read(path)


def split_path(path: str, method: str) -> tuple[str | None, int | None, str | None]:
    """(entidade, id do item, ação) a partir da rota: /automations/12/stop -> (automations, 12, stop)."""
    parts = [p for p in relative_path(path).split("/") if p]
    if not parts:
        return None, None, None
    entity = parts[0][:60]
    entity_id = next((int(p) for p in parts[1:] if p.isdigit() and len(p) < 10), None)
    tail = [p for p in parts[1:] if not p.isdigit()]
    if tail:
        action = "/".join(tail)[:60]
    else:
        action = {"POST": "create", "PUT": "update", "PATCH": "update", "DELETE": "delete"}.get(method.upper())
    return entity, entity_id, action


def mask(value: Any, depth: int = 0) -> Any:
    """Copia do corpo da requisição com segredos trocados por *** e textos cortados."""
    if depth > 5:
        return "…"
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:40]:
            out[str(key)[:60]] = "***" if SENSITIVE_KEY.search(str(key)) else mask(item, depth + 1)
        return out
    if isinstance(value, list):
        return [mask(item, depth + 1) for item in value[:20]]
    if isinstance(value, str):
        return value if len(value) <= 200 else value[:200] + "…"
    return value


def summarize_body(raw: bytes | None) -> str | None:
    if not raw or len(raw) > MAX_BODY_BYTES:
        return None
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return None
    text = json.dumps(mask(data), ensure_ascii=False, default=str)
    return text if len(text) <= MAX_DETAIL_CHARS else text[:MAX_DETAIL_CHARS] + "…"


def build_event(
    *,
    method: str,
    path: str,
    status_code: int,
    duration_ms: int,
    ip: str | None,
    user_agent: str | None,
    state: dict,
    body: bytes | None,
) -> dict | None:
    """Dados da linha de auditoria, ou None se esta requisição não deve ser registrada."""
    rel = relative_path(path)
    user_id = state.get("audit_user_id")
    login = state.get("audit_login")
    source = state.get("audit_source")
    detail = summarize_body(body)

    if rel.startswith(LOGIN_PATHS):
        source = "login"
        detail = f"resultado: {'ok' if status_code < 400 else 'recusado'}"
    elif rel.startswith("/mcp"):
        tools = state.get("audit_mcp_tools") or []
        if not tools:
            return None
        detail = "; ".join(tools)[:MAX_DETAIL_CHARS]
        source = "mcp"
    elif user_id is None:
        return None  # sem usuário identificado (ex.: 401): não enche a tabela com tentativas anônimas
    if source is None:
        source = "painel"

    entity, entity_id, action = split_path(path, method)
    return {
        "user_id": user_id,
        "user_login": (login or "")[:100] or None,
        "source": source,
        "token_prefix": state.get("audit_token_prefix"),
        "method": method.upper()[:8],
        "path": rel[:400],
        "entity": entity,
        "entity_id": entity_id,
        "action": action,
        "status_code": status_code,
        "ip": (ip or "")[:64] or None,
        "user_agent": (user_agent or "")[:200] or None,
        "detail": detail,
        "duration_ms": duration_ms,
    }


def write_event(data: dict) -> None:
    """Grava em sessão própria. Nunca levanta. Roda fora do loop (thread)."""
    global _disabled_until, _last_warning
    now = time.monotonic()
    if now < _disabled_until:
        return
    try:
        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            db.add(AuditEvent(**data))
            db.commit()
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        text = str(getattr(exc, "orig", exc)).lower()
        with _state_lock:
            if "no such table" in text or "invalid object name" in text:
                _disabled_until = now + 300
                logger.warning("Tabela audit_events ausente (migração pendente): auditoria pausada por 5 min.")
            elif now - _last_warning > 60:
                _last_warning = now
                logger.warning("Falha ao gravar auditoria: %s", exc)


# ------------------------------------------------------------------ consulta
def _apply_filters(
    query,
    *,
    user: str | None = None,
    source: str | None = None,
    method: str | None = None,
    entity: str | None = None,
    entity_id: int | None = None,
    status: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    text: str | None = None,
):
    if user:
        query = query.where(AuditEvent.user_login.like(f"%{user.strip()}%"))
    if source:
        query = query.where(AuditEvent.source == source)
    if method:
        query = query.where(AuditEvent.method == method.upper())
    if entity:
        query = query.where(AuditEvent.entity == entity)
    if entity_id is not None:
        query = query.where(AuditEvent.entity_id == entity_id)
    if status == "ok":
        query = query.where(and_(AuditEvent.status_code >= 200, AuditEvent.status_code < 400))
    elif status == "erro":
        query = query.where(AuditEvent.status_code >= 400)
    if date_from:
        query = query.where(AuditEvent.created_at >= date_from)
    if date_to:
        query = query.where(AuditEvent.created_at <= date_to)
    if text:
        like = f"%{text.strip()}%"
        query = query.where(or_(AuditEvent.path.like(like), AuditEvent.detail.like(like), AuditEvent.action.like(like)))
    return query


def list_events(db: Session, *, skip: int = 0, limit: int = 50, **filters) -> tuple[list[AuditEvent], int]:
    base = _apply_filters(select(AuditEvent), **filters)
    total = db.scalar(_apply_filters(select(func.count()).select_from(AuditEvent), **filters)) or 0
    rows = db.scalars(base.order_by(AuditEvent.id.desc()).offset(skip).limit(limit)).all()
    return list(rows), int(total)


CSV_HEADER = ["data_hora", "usuario", "origem", "token", "metodo", "caminho", "entidade", "id", "acao", "status", "ip", "detalhe"]


def export_csv(db: Session, *, limit: int = 20000, **filters) -> str:
    rows = db.scalars(_apply_filters(select(AuditEvent), **filters).order_by(AuditEvent.id.desc()).limit(limit)).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(CSV_HEADER)
    for r in rows:
        writer.writerow(
            [
                r.created_at.isoformat() if r.created_at else "",
                r.user_login or "",
                r.source,
                r.token_prefix or "",
                r.method,
                r.path,
                r.entity or "",
                r.entity_id if r.entity_id is not None else "",
                r.action or "",
                r.status_code if r.status_code is not None else "",
                r.ip or "",
                (r.detail or "").replace("\n", " "),
            ]
        )
    return buffer.getvalue()
