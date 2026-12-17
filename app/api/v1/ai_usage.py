from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.user import User
from app.schemas.ai_usage import AiUsageAssignProject, AiUsageSummary
from app.services.ai_usage_service import AiUsageService

router = APIRouter(prefix="/ai-usage", tags=["AI Usage"])


@router.get("/summary", response_model=AiUsageSummary)
def ai_usage_summary(
    days: int = Query(30, ge=1, le=365),
    date_from: date | None = Query(None, description="Primeiro dia (Brasília). Com ele, `days` é ignorado."),
    date_to: date | None = Query(None, description="Último dia (Brasília); sem ele vale só `date_from`."),
    email: str | None = Query(None, max_length=200, description="Só uma pessoa."),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Consumo de tokens do Claude Code no período, por pessoa, projeto (repositório) e modelo."""
    return AiUsageService(db).summary(days, date_from=date_from, date_to=date_to, email=email)


@router.get("/seen-keys")
def ai_usage_seen_keys(_admin: User = Depends(require_admin)):
    """Quais campos a telemetria do Claude Code envia e se o Regente usa cada um (só os nomes, nunca os valores)."""
    from app.services.telemetry_ingest_service import KEY_CATALOG

    return KEY_CATALOG.snapshot()


@router.get("/person")
def ai_usage_person(
    email: str = Query(..., max_length=200),
    days: int = Query(30, ge=1, le=365),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    limit: int = Query(300, ge=10, le=1000),
    offset: int = Query(0, ge=0, le=1_000_000),
    section: str | None = Query(None, pattern="^(calls|tools|sessions|events|metrics)$"),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Tudo que a telemetria guardou de uma pessoa no período (chamadas, ferramentas, sessões, eventos e contadores).

    Pagina com `limit` e `offset`; com `section` só uma aba é consultada (a tela abre uma por vez).
    """
    return AiUsageService(db).person_detail(email, days, date_from, date_to, limit, offset=offset, section=section)


@router.get("/unassigned-sessions")
def ai_usage_unassigned_sessions(
    days: int = Query(30, ge=1, le=365),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    email: str | None = Query(None, max_length=200),
    include_assigned: bool = Query(False, description="Inclui também as sessões que já receberam um nome à mão (para trocar ou limpar)."),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Sessões do Claude Code sem repositório Git, que podem ser ligadas a um projeto, e os nomes de projeto já conhecidos."""
    return AiUsageService(db).unassigned_sessions(days, date_from, date_to, email, include_assigned, limit, offset)


@router.post("/assign-project")
def ai_usage_assign_project(
    body: AiUsageAssignProject,
    db: Session = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    """Liga sessões a um projeto (grava o nome nas linhas sem repositório Git). Nome vazio limpa. Só admin."""
    return AiUsageService(db).assign_project(body.session_ids, body.repo_name)
