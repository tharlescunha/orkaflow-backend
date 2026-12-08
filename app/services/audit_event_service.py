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
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.audit_event import AuditEvent

logger = logging.getLogger("orkaflow.audit")

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SKIP_PREFIXES = ("/worker", "/health")
# Cadastro de máquina feito por administrador devolve token novo: não pode ficar de fora junto com as rotas do agente.
NOT_SKIPPED = ("/worker/registration",)
LOGIN_PATHS = ("/auth/login", "/auth/microsoft")
MAX_QUEUE = 500  # gravações pendentes; acima disso descarta e conta (não deixa a fila crescer sem limite)
LOGIN_FAIL_EVERY_SECONDS = 60  # no máximo 1 linha por IP+login por minuto para tentativa recusada
BODY_NOT_STORED = "[corpo não gravado: maior que 64 KB ou sem tamanho informado]"
MAX_DETAIL_CHARS = 2000
MAX_BODY_BYTES = 65536
SENSITIVE_KEY = re.compile(
    r"pass|senha|secret|token|key|value|valor|credential|authorization|auth|bearer|jwt|dsn|conn|otp|pem|cert|salt|hash"
    r"|cookie|private|pwd|content_base64|image_base64",
    re.IGNORECASE,
)
# Segredo dentro de texto livre (descrição, comando...): padrões comuns viram ***.
SECRET_IN_TEXT = re.compile(
    r"(?i)((?:pass(?:word)?|senha|pwd|secret|token|api[_-]?key|authorization)\s*[=:]\s*)\S+"
    r"|\bBearer\s+\S+|\bork_[A-Za-z0-9_-]{8,}|\beyJ[A-Za-z0-9_-]{10,}"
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
        or (rel.startswith("/tasks/") and rel.endswith("/parameters"))
        or rel.startswith("/audit/events/export")
    )


def should_audit(method: str, path: str) -> bool:
    if not enabled():
        return False
    rel = relative_path(path)
    if rel.startswith(SKIP_PREFIXES) and not rel.startswith(NOT_SKIPPED):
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
            name = str(key)
            hide = SENSITIVE_KEY.search(name) and name.lower() not in ("value_type", "is_secret")
            out[name[:60]] = "***" if hide else mask(item, depth + 1)
        return out
    if isinstance(value, list):
        return [mask(item, depth + 1) for item in value[:20]]
    if isinstance(value, str):
        text = SECRET_IN_TEXT.sub(lambda m: (m.group(1) + "***") if m.group(1) else "***", value)
        return text if len(text) <= 200 else text[:200] + "…"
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


# Rota -> (módulo do modelo, classe, campo com o nome legível): só para dar nome ao item na trilha.
LABEL_SOURCES = {
    "automations": ("app.models.automation", "Automation", "name"),
    "bots": ("app.models.bot", "Bot", "name"),
    "schedules": ("app.models.schedule", "Schedule", "name"),
    "runners": ("app.models.runner", "Runner", "name"),
    "repositories": ("app.models.repository", "Repository", "name"),
    "env-variables": ("app.models.env_variable", "EnvVariable", "name"),
    "credentials": ("app.models.credential", "Credential", "label"),
    "users": ("app.models.user", "User", "login"),
}
LABEL_KEYS = ("name", "label", "login", "title")
MAX_RESPONSE_BYTES = 65536


def lookup_label(path: str) -> str | None:
    """Nome do item que a rota vai alterar/apagar (lido ANTES da ação, senão o nome do apagado se perde). Nunca levanta."""
    try:
        entity, entity_id, _ = split_path(path, "PUT")
        source = LABEL_SOURCES.get(entity or "")
        if not source or entity_id is None:
            return None
        import importlib

        from app.core.database import SessionLocal

        model = getattr(importlib.import_module(source[0]), source[1])
        db = SessionLocal()
        try:
            obj = db.get(model, entity_id)
            value = getattr(obj, source[2], None) if obj is not None else None
        finally:
            db.close()
        return str(value)[:200] if value else None
    except Exception:  # noqa: BLE001
        return None


async def capture_json_response(response):
    """Lê o corpo (pequeno) de uma resposta JSON de criação para saber o id e o nome criados; devolve (resposta, dados).

    A resposta devolvida entrega exatamente os mesmos bytes e cabeçalhos; se passar de 64 KB, o resto segue em fluxo.
    """
    from starlette.responses import Response, StreamingResponse

    iterator = response.body_iterator
    chunks: list[bytes] = []
    size = 0
    complete = True
    async for chunk in iterator:
        chunk = chunk if isinstance(chunk, bytes) else chunk.encode()
        chunks.append(chunk)
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            complete = False
            break
    if complete:
        body = b"".join(chunks)
        rebuilt = Response(content=body, status_code=response.status_code)
        rebuilt.raw_headers = list(response.raw_headers)
        data = None
        try:
            parsed = json.loads(body)
            data = parsed if isinstance(parsed, dict) else None
        except Exception:  # noqa: BLE001
            data = None
        return rebuilt, data

    async def _rest():
        for chunk in chunks:
            yield chunk
        async for chunk in iterator:
            yield chunk

    rebuilt = StreamingResponse(_rest(), status_code=response.status_code)
    rebuilt.raw_headers = list(response.raw_headers)
    return rebuilt, None


_login_seen: dict[str, float] = {}


def _login_should_record(state: dict, status_code: int, ip: str | None) -> bool:
    """Login certo sempre; recusado no máximo 1 vez por minuto por IP+login; bloqueio por excesso (429) não entra."""
    if status_code < 400:
        return True
    if status_code == 429:
        return False
    key = f"{ip}|{state.get('audit_login')}"
    now = time.monotonic()
    with _state_lock:
        last = _login_seen.get(key)
        if last is not None and now - last < LOGIN_FAIL_EVERY_SECONDS:
            return False
        if len(_login_seen) > 5000:
            for old in [k for k, t in _login_seen.items() if now - t >= LOGIN_FAIL_EVERY_SECONDS]:
                _login_seen.pop(old, None)
            if len(_login_seen) > 5000:
                _login_seen.clear()
        _login_seen[key] = now
    return True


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
    body_omitted: bool = False,
    label: str | None = None,
    created: dict | None = None,
) -> dict | None:
    """Dados da linha de auditoria, ou None se esta requisição não deve ser registrada."""
    rel = relative_path(path)
    user_id = state.get("audit_user_id")
    login = state.get("audit_login")
    source = state.get("audit_source")
    detail = summarize_body(body) or (BODY_NOT_STORED if body_omitted else None)

    if rel.rstrip("/") in LOGIN_PATHS:
        if not _login_should_record(state, status_code, ip):
            return None
        source = "login"
        login = "".join(ch for ch in str(login or "") if ch.isprintable())[:100] or None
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
    if created:
        if entity_id is None and isinstance(created.get("id"), int):
            entity_id = created["id"]
        if not label:
            label = next((str(created[k]) for k in LABEL_KEYS if created.get(k)), None)
    return {
        "entity_label": (label or None) and label[:200],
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


_stats = {"written": 0, "dropped": 0, "failed": 0}
_pending = 0
_consecutive_failures = 0
_executor = None


def stats() -> dict:
    """Contadores para o painel (/ops/status): se `dropped` ou `failed` sobem, a trilha tem buracos."""
    paused = max(0.0, _disabled_until - time.monotonic())
    return {**_stats, "pending": _pending, "paused_seconds": int(paused)}


def submit(data: dict) -> None:
    """Entrega o evento a um executor próprio (2 threads, fila limitada). Nunca bloqueia nem levanta."""
    global _pending, _executor
    with _state_lock:
        if time.monotonic() < _disabled_until or _pending >= MAX_QUEUE:
            _stats["dropped"] += 1
            return
        if _executor is None:
            from concurrent.futures import ThreadPoolExecutor

            _executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="audit")
        _pending += 1
        executor = _executor
    try:
        executor.submit(_run, data)
    except Exception:  # noqa: BLE001
        with _state_lock:
            _pending -= 1
            _stats["dropped"] += 1


def _run(data: dict) -> None:
    global _pending
    try:
        write_event(data)
    finally:
        with _state_lock:
            _pending -= 1


def write_event(data: dict) -> None:
    """Grava em sessão própria. Nunca levanta. Roda fora do loop (thread)."""
    global _disabled_until, _last_warning, _consecutive_failures
    now = time.monotonic()
    if now < _disabled_until:
        with _state_lock:
            _stats["dropped"] += 1
        return
    try:
        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            db.add(AuditEvent(**data))
            db.commit()
        finally:
            db.close()
        with _state_lock:
            _stats["written"] += 1
            _consecutive_failures = 0
    except Exception as exc:  # noqa: BLE001
        text = str(getattr(exc, "orig", exc)).lower()
        with _state_lock:
            _stats["failed"] += 1
            _consecutive_failures += 1
            if "no such table" in text or "invalid object name" in text:
                _disabled_until = now + 300
                logger.warning("Tabela audit_events ausente (migração pendente): auditoria pausada por 5 min.")
            elif _consecutive_failures >= 5:
                _disabled_until = now + 60  # banco fora: não empilha tentativas esperando conexão
                _consecutive_failures = 0
                logger.warning("Auditoria falhou 5 vezes seguidas (%s): pausada por 1 min.", exc)
            elif now - _last_warning > 60:
                _last_warning = now
                logger.warning("Falha ao gravar auditoria: %s", exc)


# ------------------------------------------------------------------ consulta
def _like(value: str, prefix_only: bool = False) -> str:
    esc = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")
    return f"{esc}%" if prefix_only else f"%{esc}%"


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
        query = query.where(AuditEvent.user_login.like(_like(user, prefix_only=True), escape="\\"))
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
        if date_to.hour == date_to.minute == date_to.second == 0 and date_to.microsecond == 0:
            date_to = date_to + timedelta(days=1)  # só a data: vale o dia inteiro
        query = query.where(AuditEvent.created_at <= date_to)
    if text:
        like = _like(text)
        query = query.where(
            or_(
                AuditEvent.path.like(like, escape="\\"),
                AuditEvent.detail.like(like, escape="\\"),
                AuditEvent.action.like(like, escape="\\"),
            )
        )
    return query


def list_events(db: Session, *, skip: int = 0, limit: int = 50, **filters) -> tuple[list[AuditEvent], int]:
    base = _apply_filters(select(AuditEvent), **filters)
    total = db.scalar(_apply_filters(select(func.count()).select_from(AuditEvent), **filters)) or 0
    rows = db.scalars(base.order_by(AuditEvent.id.desc()).offset(skip).limit(limit)).all()
    return list(rows), int(total)


CSV_HEADER = ["data_hora", "usuario", "origem", "token", "metodo", "caminho", "entidade", "id", "nome_item", "acao", "status", "ip", "detalhe"]


def _csv_cell(value):
    """Evita injeção de fórmula: célula de texto que começa com = + - @ vira texto no Excel."""
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def export_csv(db: Session, *, limit: int = 20000, **filters) -> str:
    rows = db.scalars(_apply_filters(select(AuditEvent), **filters).order_by(AuditEvent.id.desc()).limit(limit)).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(CSV_HEADER)
    for r in rows:
        writer.writerow(
            _csv_cell(c) for c in [
                r.created_at.isoformat() if r.created_at else "",
                r.user_login or "",
                r.source,
                r.token_prefix or "",
                r.method,
                r.path,
                r.entity or "",
                r.entity_id if r.entity_id is not None else "",
                r.entity_label or "",
                r.action or "",
                r.status_code if r.status_code is not None else "",
                r.ip or "",
                (r.detail or "").replace("\n", " "),
            ]
        )
    return buffer.getvalue()
