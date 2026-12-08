from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.user import User
from app.schemas.ai_usage import AiUsageSummary
from app.services.ai_usage_service import AiUsageService

router = APIRouter(prefix="/ai-usage", tags=["AI Usage"])


@router.get("/summary", response_model=AiUsageSummary)
def ai_usage_summary(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    """Consumo de tokens do Claude Code no período, por pessoa, projeto (repositório) e modelo."""
    return AiUsageService(db).summary(days)
