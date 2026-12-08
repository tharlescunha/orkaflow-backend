import re
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from app.api.router import api_router
from app.core.config import get_settings
from app.core.exceptions import OrkaFlowException
from app.core.logging import logger
from app.core.database import SessionLocal
from app.services.permission_service import PermissionService

settings = get_settings()


# ==========================================================
# LIFESPAN (startup/shutdown)
# ==========================================================
@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_default_permissions()
    start_dbstatus()
    check_schema_on_startup()
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    debug=settings.app_debug,
    lifespan=lifespan,
    # Documentação pública só com ENABLE_PUBLIC_DOCS=true; o normal é ver na aba Integração.
    docs_url="/docs" if settings.enable_public_docs else None,
    redoc_url="/redoc" if settings.enable_public_docs else None,
    openapi_url="/openapi.json" if settings.enable_public_docs else None,
)

# ==========================================================
# CORS
# ==========================================================
app.add_middleware(
    CORSMiddleware,
    # CORS_ORIGINS no .env; o padrão é o de sempre (localhost e o front pela rede 10.50.156.202:5173).
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def check_schema_on_startup() -> None:
    """ES3: avisa (ou, com SCHEMA_CHECK_STRICT, recusa subir) se o banco está numa migração anterior à do código."""
    db = SessionLocal()
    try:
        from app.services.background_state_service import schema_status

        info = schema_status(db, force=True)
    except Exception:  # noqa: BLE001
        return
    finally:
        db.close()
    if info.get("status") == "behind":
        message = f"Banco desatualizado: está em {info.get('current')} e o código espera {info.get('head')}. Rode `alembic upgrade head`."
        logger.error(message)
        if settings.schema_check_strict:
            raise RuntimeError(message)


# ==========================================================
# DATABASE STATUS (só onde está ligado)
# ==========================================================
def start_dbstatus() -> None:
    if not settings.dbstatus_enabled:
        return
    try:
        from app.dbstatus import service

        if service.start():
            logger.info("Database Status ligado (coletor de uso em segundo plano).")
    except Exception as e:  # nunca derruba a API por causa do monitoramento
        logger.exception(f"Erro ao ligar o Database Status: {e}")


# ==========================================================
# SEED DE PERMISSÕES
# ==========================================================
def seed_default_permissions() -> None:
    db: Session = SessionLocal()
    try:
        result = PermissionService(db).seed_defaults()
        logger.info(f"Permissões seed executado: {result}")
    except Exception as e:
        logger.exception(f"Erro ao executar seed de permissões: {e}")
    finally:
        db.close()


# ==========================================================
# MIDDLEWARE (access log)
# ==========================================================
# Endpoints de alta frequência (workers/health): sem linha por request em INFO;
# só DEBUG em sucesso e WARNING/ERROR para status >= 400.
_HIGH_FREQUENCY_RE = re.compile(
    r"/(health|worker/heartbeat|worker/tasks/next|worker/screenshot|worker/tasks/[^/]+/logs(/batch)?"
    r"|worker/runner-logs|runner-logs)/?$"
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    path = request.url.path
    quiet = bool(_HIGH_FREQUENCY_RE.search(path))
    started = time.perf_counter()
    audit_body = None
    audit_body_omitted = False
    audit_label = None
    audit_created = None
    try:
        from app.services import audit_event_service as _audit

        audited = _audit.should_audit(request.method, path)
        if audited and 'json' in (request.headers.get('content-type') or ''):
            # Só lê o corpo quando o tamanho vem declarado e é pequeno (nunca um corpo sem limite, antes do login).
            declared = request.headers.get('content-length')
            if declared and declared.isdigit() and 0 < int(declared) <= _audit.MAX_BODY_BYTES:
                audit_body = await request.body()  # o Starlette guarda o corpo: a rota ainda o recebe
            else:
                audit_body_omitted = declared != '0'
        if audited and request.method in ('PUT', 'PATCH', 'DELETE'):
            from starlette.concurrency import run_in_threadpool

            audit_label = await run_in_threadpool(_audit.lookup_label, path)  # nome do item, antes da ação
    except Exception:
        audited = False
        audit_body = None

    def _record_audit(status_code: int) -> None:
        try:
            from app.core.login_throttle import client_ip

            event = _audit.build_event(
                method=request.method, path=path, status_code=status_code,
                duration_ms=int((time.perf_counter() - started) * 1000),
                ip=client_ip(request), user_agent=request.headers.get('user-agent'),
                state=dict(getattr(request.state, '_state', {}) or {}), body=audit_body,
                body_omitted=audit_body_omitted, label=audit_label, created=audit_created,
            )
            if event is not None:
                _audit.submit(event)  # em segundo plano, executor próprio e fila limitada
        except Exception:
            logger.debug('Falha ao montar evento de auditoria', exc_info=True)

    try:
        response = await call_next(request)
    except Exception:
        logger.exception(f"HTTP {request.method} {path} -> exceção não tratada")
        if audited:
            _record_audit(500)  # a ação que estourou também fica na trilha
        raise
    elapsed_ms = (time.perf_counter() - started) * 1000
    if audited:
        try:
            if (
                request.method == 'POST'
                and 200 <= response.status_code < 300
                and 'json' in (response.headers.get('content-type') or '')
                and hasattr(response, 'body_iterator')
            ):
                response, audit_created = await _audit.capture_json_response(response)  # id/nome do que foi criado
        except Exception:
            logger.debug('Falha ao ler a resposta para a auditoria', exc_info=True)
        _record_audit(response.status_code)
    msg = f"HTTP {request.method} {path} -> {response.status_code} ({elapsed_ms:.0f}ms)"

    # Cabeçalhos de segurança que não mudam o comportamento da API (JSON): sem adivinhar o tipo do conteúdo e sem
    # mandar a URL de origem. (Sem X-Frame-Options/HSTS de propósito: a tela do Database Status é embutida e o HTTPS é
    # imposto pelo Azure.)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if settings.security_headers_strict:
        from app.core.security_headers import strict_headers

        for name, value in strict_headers(
            request.url.scheme, request.headers.get("x-forwarded-proto"), settings.cors_origin_list
        ).items():
            response.headers.setdefault(name, value)

    if response.status_code >= 500:
        logger.error(msg)
    elif response.status_code >= 400:
        logger.warning(msg)
    elif quiet:
        logger.debug(msg)
    else:
        logger.info(msg)
    return response


# ==========================================================
# EXCEPTION HANDLERS
# ==========================================================
@app.exception_handler(OrkaFlowException)
async def orkaflow_exception_handler(request: Request, exc: OrkaFlowException):
    logger.warning(f"OrkaFlowException em {request.url.path}: {exc.detail}")
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.exception(f"Erro interno em {request.url.path}: {exc}")
    return JSONResponse(
        status_code=500,
        content={"detail": "Erro interno do servidor."},
    )


# ==========================================================
# ROUTES
# ==========================================================
app.include_router(api_router, prefix=settings.api_prefix)

# MCP para IAs (POST /mcp, autenticado com token de integração). ENABLE_MCP=false desliga.
if settings.enable_mcp:
    from app.mcp.server import router as mcp_router

    app.include_router(mcp_router)
