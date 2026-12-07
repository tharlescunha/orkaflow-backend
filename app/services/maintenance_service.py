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


# ----------------------------------------------------------------------- tokens do Git em mensagens antigas (S12)
URL_WITH_USERINFO_LIKE = "%://%@%"
ALREADY_MASKED_LIKE = "%://***@%"


def _has_unmasked_userinfo(column):
    """URL com usuário/token que ainda não foi mascarada (a mascarada, `://***@`, não conta de novo)."""
    return column.like(URL_WITH_USERINFO_LIKE) & ~column.like(ALREADY_MASKED_LIKE)


def _count_like(db: Session, column) -> int:
    return int(db.scalar(select(func.count()).select_from(column.class_).where(_has_unmasked_userinfo(column))) or 0)


def preview_old_tokens(db: Session) -> dict:
    """Quantas mensagens antigas parecem ter usuário:token numa URL (tasks e erros; os logs vão junto das tasks achadas)."""
    from app.models.task import Task

    return {
        "tasks": _count_like(db, Task.final_message),
        "task_errors_message": _count_like(db, TaskError.message),
        "task_errors_stacktrace": _count_like(db, TaskError.stacktrace),
    }


def mask_old_tokens(db: Session, *, max_batches: int = DEFAULT_MAX_BATCHES, pause_seconds: float = PAUSE_BETWEEN_BATCHES_SECONDS) -> dict:
    """Troca `usuário:token@` por `***@` nas mensagens já gravadas. Só altera quem de fato muda; lotes pequenos, um commit por lote.

    Cobre tasks.final_message, task_errors.message/stacktrace e os task_logs das tasks achadas (busca por task_id, que é
    indexado: varrer os 18 milhões de logs por texto pesaria no banco).
    """
    from app.core.text_masking import mask_url_credentials
    from app.models.task import Task
    from app.models.task_log import TaskLog

    max_batches = max(1, min(int(max_batches), HARD_MAX_BATCHES))
    masked = {"tasks": 0, "task_errors": 0, "task_logs": 0}
    batches = 0
    finished = True

    last_id = 0
    while True:
        if batches >= max_batches:
            finished = False
            break
        rows = db.execute(
            select(Task.id, Task.final_message)
            .where(Task.id > last_id, _has_unmasked_userinfo(Task.final_message))
            .order_by(Task.id)
            .limit(BATCH_SIZE)
        ).all()
        if not rows:
            break
        task_ids = []
        for task_id, message in rows:
            new = mask_url_credentials(message)
            if new != message:
                db.execute(update(Task).where(Task.id == task_id).values(final_message=new))
                masked["tasks"] += 1
            task_ids.append(task_id)
        for log_id, text in db.execute(
            select(TaskLog.id, TaskLog.message).where(TaskLog.task_id.in_(task_ids), _has_unmasked_userinfo(TaskLog.message))
        ).all():
            new = mask_url_credentials(text)
            if new != text:
                db.execute(update(TaskLog).where(TaskLog.id == log_id).values(message=new))
                masked["task_logs"] += 1
        db.commit()
        batches += 1
        last_id = rows[-1][0]
        if len(rows) < BATCH_SIZE:
            break
        if pause_seconds:
            time.sleep(pause_seconds)

    last_id = 0
    while True:
        if batches >= max_batches:
            finished = False
            break
        rows = db.execute(
            select(TaskError.id, TaskError.message, TaskError.stacktrace)
            .where(
                TaskError.id > last_id,
                _has_unmasked_userinfo(TaskError.message) | _has_unmasked_userinfo(TaskError.stacktrace),
            )
            .order_by(TaskError.id)
            .limit(BATCH_SIZE)
        ).all()
        if not rows:
            break
        for error_id, message, stacktrace in rows:
            new_message, new_trace = mask_url_credentials(message), mask_url_credentials(stacktrace)
            if new_message != message or new_trace != stacktrace:
                db.execute(update(TaskError).where(TaskError.id == error_id).values(message=new_message, stacktrace=new_trace))
                masked["task_errors"] += 1
        db.commit()
        batches += 1
        last_id = rows[-1][0]
        if len(rows) < BATCH_SIZE:
            break
        if pause_seconds:
            time.sleep(pause_seconds)

    if any(masked.values()):
        logger.info("Tokens do Git mascarados em mensagens antigas: %s (%s lote(s))", masked, batches)
    return {**masked, "batches": batches, "finished": finished}


# ------------------------------------------------------------------------- logs antigos das tasks (D3)
MIN_LOG_RETENTION_DAYS = 30
LOG_TASKS_PER_BATCH = 5


def _validate_log_days(days: int) -> int:
    days = int(days)
    if days < MIN_LOG_RETENTION_DAYS:
        raise ValueError(f"Guarde pelo menos {MIN_LOG_RETENTION_DAYS} dias de logs de task.")
    return days


def preview_old_task_logs(db: Session, days: int) -> dict:
    """Quantas tasks terminadas há mais de `days` dias ainda têm logs. Só conta tasks (a tabela de logs é grande demais para contar linhas)."""
    from sqlalchemy import exists

    from app.models.task import Task
    from app.models.task_log import TaskLog

    days = _validate_log_days(days)
    cutoff = _cutoff(days)
    total = int(
        db.scalar(
            select(func.count()).select_from(Task).where(Task.finished_at < cutoff, exists().where(TaskLog.task_id == Task.id))
        )
        or 0
    )
    return {"retention_days": days, "cutoff": cutoff, "tasks_with_old_logs": total}


def purge_old_task_logs(
    db: Session,
    days: int,
    *,
    max_batches: int = DEFAULT_MAX_BATCHES,
    pause_seconds: float = PAUSE_BETWEEN_BATCHES_SECONDS,
) -> dict:
    """Apaga os logs das tasks terminadas há mais de `days` dias. A task, o erro e o resultado ficam; só as linhas de log saem.

    Anda por task (poucas por lote) e apaga pelo task_id, que é indexado: nunca varre a tabela inteira de logs. Cada lote é um
    commit; desligado por padrão no processo de segundo plano (MAINTENANCE_TASK_LOGS_RETENTION_DAYS=0).
    """
    from sqlalchemy import delete, exists

    from app.models.task import Task
    from app.models.task_log import TaskLog

    days = _validate_log_days(days)
    max_batches = max(1, min(int(max_batches), HARD_MAX_BATCHES))
    cutoff = _cutoff(days)

    tasks_cleaned = 0
    rows_deleted = 0
    batches = 0
    finished = False
    while batches < max_batches:
        task_ids = db.scalars(
            select(Task.id)
            .where(Task.finished_at < cutoff, exists().where(TaskLog.task_id == Task.id))
            .order_by(Task.id)
            .limit(LOG_TASKS_PER_BATCH)
        ).all()
        if not task_ids:
            finished = True
            break
        result = db.execute(delete(TaskLog).where(TaskLog.task_id.in_(task_ids)))
        db.commit()
        rows_deleted += max(int(result.rowcount or 0), 0)
        tasks_cleaned += len(task_ids)
        batches += 1
        if pause_seconds:
            time.sleep(pause_seconds)

    if rows_deleted:
        logger.info("Logs de task apagados: %s linhas de %s tasks (mais velhas que %s dias, %s lote(s))", rows_deleted, tasks_cleaned, days, batches)
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "tasks_cleaned": tasks_cleaned,
        "rows_deleted": rows_deleted,
        "batches": batches,
        "finished": finished,
    }


# ------------------------------------------------------------------------- anexos antigos das tasks (D3)
ATTACHMENTS_PER_BATCH = 20


def preview_old_attachments(db: Session, days: int) -> dict:
    """Quantos anexos (e quantos MB) de tasks terminadas há mais de `days` dias seriam apagados. Só conta."""
    from app.models.task import Task
    from app.models.task_attachment import TaskAttachment

    days = _validate_log_days(days)
    cutoff = _cutoff(days)
    count, total_bytes = db.execute(
        select(func.count(TaskAttachment.id), func.coalesce(func.sum(TaskAttachment.size_bytes), 0))
        .join(Task, Task.id == TaskAttachment.task_id)
        .where(Task.finished_at < cutoff)
    ).one()
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "attachments": int(count or 0),
        "megabytes": round(int(total_bytes or 0) / (1024 * 1024), 1),
    }


def purge_old_attachments(
    db: Session,
    days: int,
    *,
    max_batches: int = DEFAULT_MAX_BATCHES,
    pause_seconds: float = PAUSE_BETWEEN_BATCHES_SECONDS,
) -> dict:
    """Apaga os arquivos anexados por robôs em tasks terminadas há mais de `days` dias (mínimo 30). A task, o erro e os
    logs ficam; só o arquivo sai. Lotes pequenos por id, um commit por lote, com pausa. Não tem volta."""
    from sqlalchemy import delete

    from app.models.task import Task
    from app.models.task_attachment import TaskAttachment

    days = _validate_log_days(days)
    max_batches = max(1, min(int(max_batches), HARD_MAX_BATCHES))
    cutoff = _cutoff(days)

    deleted = 0
    freed_bytes = 0
    batches = 0
    finished = False
    while batches < max_batches:
        rows = db.execute(
            select(TaskAttachment.id, TaskAttachment.size_bytes)
            .join(Task, Task.id == TaskAttachment.task_id)
            .where(Task.finished_at < cutoff)
            .order_by(TaskAttachment.id)
            .limit(ATTACHMENTS_PER_BATCH)
        ).all()
        if not rows:
            finished = True
            break
        db.execute(delete(TaskAttachment).where(TaskAttachment.id.in_([r[0] for r in rows])))
        db.commit()
        deleted += len(rows)
        freed_bytes += sum(int(r[1] or 0) for r in rows)
        batches += 1
        if pause_seconds:
            time.sleep(pause_seconds)

    if deleted:
        logger.info("Anexos de task apagados: %s (%.1f MB; mais velhos que %s dias, %s lote(s))", deleted, freed_bytes / 1048576, days, batches)
    return {
        "retention_days": days,
        "cutoff": cutoff,
        "deleted": deleted,
        "megabytes": round(freed_bytes / (1024 * 1024), 1),
        "batches": batches,
        "finished": finished,
    }
