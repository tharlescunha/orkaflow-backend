"""Leitura e gravação do último print de cada máquina (tabela `runner_screenshots`, com reserva na coluna antiga)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.runner_screenshot import RunnerScreenshot
from app.services.task_rules import as_aware


def latest_at(db: Session, runner) -> datetime | None:
    """Horário do último print: o da tabela nova ou, se for mais novo, o da coluna antiga (prints de antes da troca)."""
    row = db.get(RunnerScreenshot, runner.id)
    times = [t for t in (row.captured_at if row else None, runner.last_screenshot_at) if t is not None]
    return max(times, key=as_aware) if times else None


def latest_image(db: Session, runner):
    """Imagem do último print (bytes, memoryview ou texto, como vier do banco); None se a máquina nunca enviou."""
    row = db.get(RunnerScreenshot, runner.id)
    if row is not None and row.image:
        return row.image
    return runner.last_screenshot_image or None


def _store(db: Session, runner_id: int, image: bytes, digest: str, now: datetime) -> None:
    row = db.get(RunnerScreenshot, runner_id)
    if row is None:
        db.add(RunnerScreenshot(runner_id=runner_id, image=image, digest=digest, captured_at=now))
    elif row.digest == digest:
        # Imagem igual à gravada (tela parada): só o horário, sem regravar a imagem.
        row.captured_at = now
    else:
        row.image = image
        row.digest = digest
        row.captured_at = now
    db.commit()


def save(db: Session, runner_id: int, image: bytes, digest: str, now: datetime) -> None:
    try:
        _store(db, runner_id, image, digest, now)
    except IntegrityError:
        # Dois prints da mesma máquina criaram a linha ao mesmo tempo: o segundo refaz como atualização.
        db.rollback()
        _store(db, runner_id, image, digest, now)


def clear(db: Session, runner_id: int) -> None:
    db.execute(delete(RunnerScreenshot).where(RunnerScreenshot.runner_id == runner_id))
