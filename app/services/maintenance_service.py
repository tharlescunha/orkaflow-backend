# app/services/maintenance_service.py
"""Manutenção do banco: limpa os prints de erro antigos (o que mais pesa) sem apagar o registro do erro.

Cada erro de task guarda a imagem da tela em `task_errors.error_screenshot` (centenas de KB). Passados poucos dias a
imagem não serve mais, mas o texto do erro, o traceback e a task continuam. Esta rotina coloca NULL só na imagem.

Cuidados para não atrapalhar o orquestrador:
- lotes pequenos (50 linhas), um commit por lote e uma pausa entre eles;
- avança por id (varre a tabela uma vez só, sem recomeçar a cada lote);
- limite de lotes por chamada, para a rotina nunca ficar segurando o banco;
- desligada por padrão no processo de segundo plano (MAINTENANCE_SCREENSHOT_RETENTION_DAYS=0).
"""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.task_error import TaskError

logger = logging.getLogger(__name__)

BATCH_SIZE = 50
DEFAULT_MAX_BATCHES = 10
HARD_MAX_BATCHES = 50
PAUSE_BETWEEN_BATCHES_SECONDS = 1.0
MIN_RETENTION_DAYS = 1


def _cutoff(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


def _validate_days(days: int) -> int:
    days = int(days)
    if days < MIN_RETENTION_DAYS:
        raise ValueError(f"Guarde pelo menos {MIN_RETENTION_DAYS} dia de prints.")
    return days


def preview_old_screenshots(db: Session, days: int, *, limit: int = 100000) -> dict:
    """Quantos prints de erro seriam limpos (só conta; o tamanho exato exigiria ler as imagens e pesa no banco)."""
    days = _validate_days(days)
    cutoff = _cutoff(days)
    # Conta no máximo `limit` para a pergunta nunca virar uma varredura longa.
    limited = (
        select(TaskError.id)
        .where(TaskError.error_screenshot.is_not(None), TaskError.created_at < cutoff)
        .limit(limit + 1)
        .subquery()
    )
    total = int(db.scalar(select(func.count()).select_from(limited)) or 0)
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "prints_to_clear": min(total, limit),
        "more_than_limit": total > limit,
    }


def clear_old_screenshots(
    db: Session,
    days: int,
    *,
    max_batches: int = DEFAULT_MAX_BATCHES,
    pause_seconds: float = PAUSE_BETWEEN_BATCHES_SECONDS,
) -> dict:
    """Limpa a imagem dos erros com mais de `days` dias, em lotes. Devolve quantos limpou e se ainda sobrou."""
    days = _validate_days(days)
    max_batches = max(1, min(int(max_batches), HARD_MAX_BATCHES))
    cutoff = _cutoff(days)

    cleared = 0
    batches = 0
    last_id = 0
    finished = False
    while batches < max_batches:
        ids = db.scalars(
            select(TaskError.id)
            .where(
                TaskError.id > last_id,
                TaskError.error_screenshot.is_not(None),
                TaskError.created_at < cutoff,
            )
            .order_by(TaskError.id)
            .limit(BATCH_SIZE)
        ).all()
        if not ids:
            finished = True
            break
        db.execute(update(TaskError).where(TaskError.id.in_(ids)).values(error_screenshot=None))
        db.commit()
        cleared += len(ids)
        batches += 1
        last_id = ids[-1]
        if len(ids) < BATCH_SIZE:
            finished = True
            break
        if pause_seconds:
            time.sleep(pause_seconds)

    if cleared:
        logger.info("Prints de erro limpos: %s (mais velhos que %s dias, %s lote(s))", cleared, days, batches)
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "cleared": cleared,
        "batches": batches,
        "finished": finished,
    }
