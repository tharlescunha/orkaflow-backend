"""UX7: guarda e lê a saúde da máquina informada no batimento. Nunca atrapalha o batimento (fail-open)."""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.runner_health import RunnerHealthInfo
from app.services.task_rules import as_aware

logger = logging.getLogger("orkaflow.runner_health")
REFRESH_EVERY = timedelta(minutes=5)


def _clean(payload) -> dict | None:
    free = getattr(payload, "disk_free_gb", None)
    total = getattr(payload, "disk_total_gb", None)
    flags = (getattr(payload, "optional_flags", None) or "").strip()[:300] or None
    started = (getattr(payload, "worker_started_at", None) or "").strip()[:40] or None
    if free is None and total is None and flags is None and started is None:
        return None
    return {
        "disk_free_gb": round(float(free), 1) if free is not None else None,
        "disk_total_gb": round(float(total), 1) if total is not None else None,
        "optional_flags": flags,
        "worker_started_at": started,
    }


def record(db: Session, runner_id: int, payload) -> None:
    """Grava só quando mudou ou a cada 5 min. Nunca levanta."""
    data = _clean(payload)
    if data is None:
        return
    try:
        now = datetime.now(UTC)
        row = db.scalar(select(RunnerHealthInfo).where(RunnerHealthInfo.runner_id == runner_id))
        if row is None:
            db.add(RunnerHealthInfo(runner_id=runner_id, reported_at=now, **data))
            db.commit()
            return
        same = all(getattr(row, k) == v for k, v in data.items())
        if same and as_aware(row.reported_at) > now - REFRESH_EVERY:
            return
        for key, value in data.items():
            setattr(row, key, value)
        row.reported_at = now
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.debug("Não foi possível gravar a saúde da máquina %s.", runner_id, exc_info=True)


def _rotation_pending_ids(db: Session) -> set[int]:
    """Máquinas com troca de token pedida e ainda não feita. Falha aberta: sem a tabela, devolve vazio."""
    try:
        from app.models.runner_token_state import RunnerTokenState

        rows = db.scalars(select(RunnerTokenState.runner_id).where(RunnerTokenState.requested_at.is_not(None))).all()
        return set(rows)
    except Exception:  # noqa: BLE001
        db.rollback()
        return set()


def read_all(db: Session) -> list[dict]:
    try:
        rows = db.scalars(select(RunnerHealthInfo)).all()
    except Exception:  # noqa: BLE001
        db.rollback()
        return []
    pending = _rotation_pending_ids(db)
    out = []
    for row in rows:
        free, total = row.disk_free_gb, row.disk_total_gb
        pct = round(100 * free / total) if free is not None and total else None
        out.append(
            {
                "runner_id": row.runner_id,
                "disk_free_gb": free,
                "disk_total_gb": total,
                "disk_free_pct": pct,
                "disk_low": bool(free is not None and (free < 5 or (pct is not None and pct < 10))),
                "optional_flags": [f for f in (row.optional_flags or "").split(",") if f],
                "worker_started_at": row.worker_started_at,
                "reported_at": row.reported_at,
                "token_rotation_pending": row.runner_id in pending,
            }
        )
    return out
